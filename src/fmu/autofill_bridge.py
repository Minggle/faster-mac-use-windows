# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Atomic form-metadata extractor, OTP handoff planner, and confirmation-gated fill bridge for Agent Autofill."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import urlparse

_SPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^a-z0-9]+")
_UID_TOKEN_RE = re.compile(r"^@(?:u|a|e|ocr)\d{1,8}$", re.IGNORECASE)
_REQUIRED_SUFFIX_RE = re.compile(r"(?:\s*[✱*†‡]+|\s*\(required\))\s*$", re.IGNORECASE)
_SNAPSHOT_LINE_RE = re.compile(
    r'^(?:([+~-])\s+)?(@(?:u|a|e|ocr)\d+)\s+([a-zA-Z0-9:_-]+)(?:\s+"([^"]*)")?(.*)$'
)
_VAL_ATTR_RE = re.compile(r'\bval="([^"]*)"')
_ORIGIN_ATTR_RE = re.compile(r'\borigin="([^"]*)"')

_SKIP_INPUT_TYPES = frozenset({"hidden", "submit", "button", "reset", "image", "file"})
_SELECT_PLACEHOLDER_VALUES = frozenset(
    {"", "select", "select...", "choose", "choose...", "--", "none", "please select"}
)
_VOID_HTML_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

_MATCH_FORM_FIELD_KEYS = frozenset(
    {
        "uid",
        "field_id",
        "label",
        "display_name",
        "required",
        "name",
        "autocomplete",
        "type",
        "role",
        "aria_label",
        "placeholder",
        "section",
        "group_legend",
        "maxlength",
        "inputmode",
        "obscured",
        "blocked",
        "validation_error",
        "task_specific",
        "consent",
        "page_default",
        "value_state",
    }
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
    "passcode",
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
    " adyen",
    "squareup.com",
    "squarecdn.com",
    "checkout.com",
    "recurly.com",
    "zuora.com",
    "cybersource.com",
    "worldpay.com",
    "paypal.com",
)
_CONSENT_TERMS = (
    "consent",
    "marketing",
    "opt in",
    "terms of service",
    "terms and conditions",
    "agree and continue",
    "i agree",
    "privacy policy",
)
_SUBMIT_BUTTON_TERMS = (
    "submit",
    "continue",
    "next",
    "sign in",
    "log in",
    "login",
    "sign up",
    "register",
    "create account",
    "complete",
    "place order",
    "pay",
    "checkout",
    "confirm",
    "verify",
    "save",
    "apply",
    "send",
    "book",
)


class JsonDict(dict):
    """Dict that renders as valid JSON when returned directly from cua_repl."""

    def __str__(self) -> str:
        return json.dumps(self, ensure_ascii=False)


class JsonList(list):
    """List that renders as valid JSON when returned directly from cua_repl."""

    def __str__(self) -> str:
        return json.dumps(self, ensure_ascii=False)


def _clean_text(raw: Any, max_len: int = 160) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = _SPACE_RE.sub(" ", raw).strip()
    if len(cleaned) > max_len:
        return cleaned[:max_len].rstrip()
    return cleaned


def _norm_tokens(raw: Any) -> str:
    text = _clean_text(raw, 240).lower()
    if not text:
        return ""
    text = _REQUIRED_SUFFIX_RE.sub("", text)
    text = text.replace("/", " ").replace("&", " and ")
    text = _PUNCT_RE.sub(" ", text)
    return _SPACE_RE.sub(" ", text).strip()


def _has_term(text: str, terms: tuple[str, ...]) -> bool:
    norm = _norm_tokens(text)
    if not norm:
        return False
    padded = f" {norm} "
    return any(f" {term} " in padded for term in terms)


def normalize_target_origin(url: str | None) -> str | None:
    """Extract scheme://host[:port] from a URL, stripping path, query, fragment, and credentials."""
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw or raw.lower().startswith(("about:", "data:", "javascript:", "blob:", "chrome:")):
        return None
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").rstrip(".").lower()
    if scheme not in {"http", "https"} or not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is None or (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _detect_section_from_text(text: str) -> str | None:
    norm = _norm_tokens(text)
    if not norm:
        return None
    has_ship = any(tok in f" {norm} " for tok in (" shipping ", " delivery ", " ship to "))
    has_bill = any(tok in f" {norm} " for tok in (" billing ", " bill to "))
    if has_ship and not has_bill:
        return "shipping"
    if has_bill and not has_ship:
        return "billing"
    return None


def _parse_autocomplete_tokens(ac: str) -> tuple[str | None, str | None]:
    if not ac or not ac.strip():
        return None, None
    section: str | None = None
    filtered: list[str] = []
    for raw_tok in ac.strip().lower().split():
        if raw_tok in {"shipping", "billing"}:
            section = raw_tok
        elif raw_tok.startswith("section-") or raw_tok in {
            "home",
            "work",
            "mobile",
            "fax",
            "pager",
            "webauthn",
        }:
            continue
        else:
            filtered.append(raw_tok)
    return section, (filtered[-1] if filtered else None)


def _sanitize_descriptor(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize one raw control dict into the exact value-free match_form_fields schema."""
    out: dict[str, Any] = {}
    uid = _clean_text(raw.get("uid"), 24)
    if uid and not uid.startswith("@") and re.fullmatch(r"(?:u|a|e|ocr)\d{1,8}", uid, re.IGNORECASE):
        uid = f"@{uid}"
    if uid and _UID_TOKEN_RE.fullmatch(uid):
        out["uid"] = uid.lower()

    field_id = _clean_text(raw.get("field_id"), 128) or _clean_text(raw.get("id"), 128) or _clean_text(raw.get("name"), 128) or out.get("uid", "")
    if field_id:
        out["field_id"] = field_id

    aria_label = _clean_text(raw.get("aria_label"), 160)
    placeholder = _clean_text(raw.get("placeholder"), 160)
    legend = _clean_text(raw.get("group_legend"), 160)
    name = _clean_text(raw.get("name"), 128)
    label = (
        _clean_text(raw.get("label"), 160)
        or _clean_text(raw.get("display_name"), 160)
        or aria_label
        or placeholder
        or legend
        or name
        or field_id
        or out.get("uid", "")
    )
    if not label:
        return {}
    out["label"] = label

    inferred_req = bool(_REQUIRED_SUFFIX_RE.search(label))
    out["required"] = bool(raw.get("required") or inferred_req)

    for str_key, cap in (
        ("name", 128),
        ("autocomplete", 128),
        ("type", 64),
        ("role", 64),
        ("aria_label", 160),
        ("placeholder", 160),
        ("inputmode", 64),
        ("group_legend", 160),
    ):
        val = _clean_text(raw.get(str_key), cap)
        if val:
            out[str_key] = val

    ac_sec, _ = _parse_autocomplete_tokens(out.get("autocomplete", ""))
    sec = (
        _clean_text(raw.get("section"), 32).lower()
        or ac_sec
        or _detect_section_from_text(label)
        or _detect_section_from_text(name)
        or _detect_section_from_text(legend)
    )
    if sec in {"shipping", "billing"}:
        out["section"] = sec

    raw_max = raw.get("maxlength")
    if isinstance(raw_max, int) and not isinstance(raw_max, bool) and 1 <= raw_max <= 10000:
        out["maxlength"] = raw_max
    elif isinstance(raw_max, str) and raw_max.strip().isdigit():
        parsed_max = int(raw_max.strip())
        if 1 <= parsed_max <= 10000:
            out["maxlength"] = parsed_max

    input_type = out.get("type", "").lower()
    role = out.get("role", "").lower()
    if (
        raw.get("consent") is True
        or ((input_type in {"checkbox", "radio"} or role in {"checkbox", "switch"}) and _has_term(label, _CONSENT_TERMS))
    ):
        out["consent"] = True

    for flag in ("obscured", "blocked", "validation_error", "task_specific"):
        if raw.get(flag) is True:
            out[flag] = True

    if raw.get("page_default") is True or raw.get("value_state") == "page_default":
        out["page_default"] = True
        out["value_state"] = "page_default"

    # Enforce strict allowlist and ensure raw values never leak
    return {k: v for k, v in out.items() if k in _MATCH_FORM_FIELD_KEYS}


def _is_otp_descriptor(field: dict[str, Any]) -> bool:
    label = field.get("label", "")
    placeholder = field.get("placeholder", "")
    name = field.get("name", "")
    _, ac_tok = _parse_autocomplete_tokens(field.get("autocomplete", ""))
    if ac_tok == "one-time-code":
        return True
    for text in (label, placeholder, name, field.get("field_id", "")):
        if _has_term(text, _OTP_TERMS):
            return True
    max_len = field.get("maxlength")
    inputmode = field.get("inputmode", "").lower()
    if isinstance(max_len, int) and 4 <= max_len <= 8 and inputmode in {"numeric", "decimal"}:
        combined = f"{label} {placeholder} {name}"
        if any(k in _norm_tokens(combined) for k in ("code", "verify", "digit", "pin", "token", "auth")):
            return True
    return False


def _detect_split_otp_boxes(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect 4..8 consecutive maxlength=1 single-digit verification inputs."""
    run: list[dict[str, Any]] = []
    for f in fields:
        is_single_box = (
            f.get("maxlength") == 1
            and f.get("type", "text").lower() in {"text", "tel", "number"}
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


LIVE_DOM_EXTRACT_JS = r"""
((opts) => {
  const rootSel = (opts && opts.selector) ? String(opts.selector).trim() : "";
  if (window.__fmu && typeof window.__fmu.collectSnapshot === "function") {
    try { window.__fmu.collectSnapshot("", 320, false, true); } catch (_) {}
  }
  const store = window.__fmuStore || null;
  let fallbackSeq = 1;

  function clean(s, cap = 160) {
    const c = String(s || "").replace(/\s+/g, " ").trim();
    return c.length > cap ? c.slice(0, cap).trim() : c;
  }

  function tagOf(el) {
    return (el && typeof el.tagName === "string") ? el.tagName.toLowerCase() : "";
  }

  function ensureUid(el, roleHint, labelHint) {
    if (store && store.elToUid) {
      let uid = store.elToUid.get(el);
      if (!uid) {
        uid = "@u" + (store.nextUid++);
        store.elToUid.set(el, uid);
      }
      if (store.uidToRef) store.uidToRef.set(uid, new WeakRef(el));
      if (store.uidToMeta && !store.uidToMeta.has(uid)) {
        store.uidToMeta.set(uid, { role: roleHint || tagOf(el), label: labelHint || "" });
      }
      return uid;
    }
    return "@u" + (fallbackSeq++);
  }

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.hasAttribute && (el.hasAttribute("data-fmu-cursor") || el.getAttribute("aria-hidden") === "true")) {
      return false;
    }
    let cur = el;
    while (cur && cur !== document.documentElement) {
      const p = cur.parentElement;
      if (p && tagOf(p) === "details" && !p.open && tagOf(cur) !== "summary") return false;
      cur = p;
    }
    const st = window.getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden" || st.opacity === "0") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function queryDeep(sel, root) {
    const out = [];
    const seen = new Set();
    function walk(node) {
      if (!node || !node.querySelectorAll) return;
      const matched = node.querySelectorAll(sel);
      for (let i = 0; i < matched.length; i++) {
        const m = matched[i];
        if (!seen.has(m)) {
          seen.add(m);
          out.push(m);
        }
      }
      const all = node.querySelectorAll("*");
      for (let i = 0; i < all.length; i++) {
        const sr = all[i].shadowRoot;
        if (sr) walk(sr);
      }
    }
    walk(root);
    return out;
  }

  function resolveLabelledBy(el) {
    const raw = el.getAttribute && el.getAttribute("aria-labelledby");
    if (!raw) return "";
    const parts = [];
    for (const id of raw.split(/\s+/)) {
      if (!id) continue;
      const ref = document.getElementById(id);
      if (ref) {
        const t = clean(ref.innerText || ref.textContent || "");
        if (t) parts.push(t);
      }
    }
    return clean(parts.join(" "));
  }

  function resolveExplicitLabel(el) {
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl) return clean(lbl.innerText || lbl.textContent || "");
      } catch (_) {}
    }
    const wrap = el.closest && el.closest("label");
    if (wrap) {
      const clone = wrap.cloneNode(true);
      const inputs = clone.querySelectorAll("input, select, textarea, button");
      for (let i = 0; i < inputs.length; i++) inputs[i].remove();
      const wt = clean(clone.innerText || clone.textContent || "");
      if (wt) return wt;
    }
    return "";
  }

  function resolveLegendAndSection(el) {
    let legend = "";
    let section = "";
    let cur = el.parentElement;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      if (tagOf(cur) === "fieldset" && !legend) {
        const leg = cur.querySelector("legend");
        if (leg) legend = clean(leg.innerText || leg.textContent || "");
      }
      const blob = clean(
        [
          legend,
          cur.getAttribute && cur.getAttribute("aria-label"),
          cur.getAttribute && cur.getAttribute("data-section"),
          cur.id,
          typeof cur.className === "string" ? cur.className : ""
        ].filter(Boolean).join(" "),
        200
      ).toLowerCase();
      if (!section && blob) {
        const ship = /\b(shipping|delivery|ship[-_\s]?to)\b/.test(blob);
        const bill = /\b(billing|bill[-_\s]?to)\b/.test(blob);
        if (ship && !bill) section = "shipping";
        else if (bill && !ship) section = "billing";
      }
      cur = cur.parentElement;
    }
    return { legend, section };
  }

  const openModals = Array.from(
    document.querySelectorAll("dialog[open], [role='dialog'][aria-modal='true']")
  ).filter(isVisible);

  function isObscuredByModal(el) {
    if (openModals.length === 0) return false;
    for (const m of openModals) {
      if (m.contains(el)) return false;
    }
    return true;
  }

  const scopeRoot = rootSel ? (document.querySelector(rootSel) || document) : document;
  const controlSel = "input, select, textarea, iframe, [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only'], [role='textbox'], [role='combobox'], [role='checkbox'], [role='radio'], [role='switch']";
  const nodes = queryDeep(controlSel, scopeRoot);
  const fields = [];
  const paymentIframes = [];
  const skipTypes = new Set(["hidden", "submit", "button", "reset", "image", "file"]);
  const selectPlaceholders = new Set(["", "select", "select...", "choose", "choose...", "--", "none", "please select"]);

  for (const el of nodes) {
    if (!isVisible(el) || el.disabled || (el.getAttribute && el.getAttribute("aria-disabled") === "true")) continue;
    const tag = tagOf(el);
    if (tag === "iframe") {
      const src = String(el.getAttribute("src") || el.src || "").trim();
      let iframeOrigin = "";
      if (src && src !== "about:blank" && !src.startsWith("javascript:")) {
        try { iframeOrigin = new URL(src, location.href).origin; } catch (_) {}
      }
      if (!iframeOrigin || iframeOrigin === "null" || iframeOrigin === location.origin) continue;
      const iLabel = clean(el.getAttribute("title") || el.getAttribute("aria-label") || el.getAttribute("name") || el.id || iframeOrigin);
      const uid = ensureUid(el, "iframe", iLabel);
      paymentIframes.push({ uid, label: iLabel, origin: iframeOrigin });
      continue;
    }

    const inputType = tag === "input"
      ? String(el.getAttribute("type") || "text").toLowerCase().trim()
      : (tag === "select" ? "select" : (tag === "textarea" ? "textarea" : "text"));
    if (tag === "input" && skipTypes.has(inputType)) continue;

    const labelledBy = resolveLabelledBy(el);
    const ariaLabel = clean(el.getAttribute && el.getAttribute("aria-label"));
    const explicitLabel = resolveExplicitLabel(el);
    const placeholder = clean(
      (el.getAttribute && (el.getAttribute("placeholder") || el.getAttribute("data-placeholder") || el.getAttribute("aria-placeholder"))) || ""
    );
    const titleAttr = clean(el.getAttribute && el.getAttribute("title"));
    const { legend, section } = resolveLegendAndSection(el);
    const nameAttr = clean(el.getAttribute && el.getAttribute("name"), 128);
    const idAttr = clean(el.id || "", 128);
    const explicitRole = clean(el.getAttribute && el.getAttribute("role"), 64).toLowerCase();
    const role = explicitRole || (tag === "select" ? "combobox" : (inputType === "checkbox" || inputType === "radio" ? inputType : "textbox"));

    const preLabel = labelledBy || ariaLabel || explicitLabel || placeholder || titleAttr || legend || nameAttr || idAttr;
    const uid = ensureUid(el, tag === "input" ? ("input:" + inputType) : role, preLabel);
    const label = preLabel || uid;

    let hasPageDefault = false;
    if (tag === "input") {
      if (inputType === "checkbox" || inputType === "radio") {
        hasPageDefault = false;
      } else {
        hasPageDefault = Boolean(String(el.value || "").trim());
      }
    } else if (tag === "textarea") {
      hasPageDefault = Boolean(String(el.value || "").trim());
    } else if (tag === "select") {
      const selOpt = el.selectedOptions && el.selectedOptions[0];
      const rawVal = String(el.value || "").trim().toLowerCase();
      const optTxt = selOpt ? String(selOpt.textContent || "").trim().toLowerCase() : "";
      hasPageDefault = Boolean(rawVal && !selectPlaceholders.has(rawVal) && !selectPlaceholders.has(optTxt) && el.selectedIndex > 0);
    }

    const item = {
      uid,
      field_id: idAttr || nameAttr || uid,
      label,
      required: Boolean(el.required || (el.getAttribute && el.getAttribute("aria-required") === "true"))
    };
    if (nameAttr) item.name = nameAttr;
    const ac = clean(el.getAttribute && el.getAttribute("autocomplete"), 128);
    if (ac) item.autocomplete = ac;
    if (inputType) item.type = inputType;
    if (role) item.role = role;
    if (ariaLabel) item.aria_label = ariaLabel;
    if (placeholder) item.placeholder = placeholder;
    const im = clean(el.getAttribute && el.getAttribute("inputmode"), 64);
    if (im) item.inputmode = im;
    const maxLen = el.maxLength;
    if (typeof maxLen === "number" && maxLen >= 1 && maxLen <= 10000) item.maxlength = maxLen;
    if (section) item.section = section;
    if (legend) item.group_legend = legend;
    if (hasPageDefault) {
      item.page_default = true;
      item.value_state = "page_default";
    }
    if (el.getAttribute && el.getAttribute("aria-invalid") === "true") {
      item.validation_error = true;
    }
    if (isObscuredByModal(el)) {
      item.obscured = true;
    }
    fields.push(item);
  }

  const submitControls = [];
  const btnNodes = queryDeep("button, input[type='submit'], input[type='button'], [role='button']", scopeRoot);
  for (const btn of btnNodes) {
    if (!isVisible(btn) || btn.disabled) continue;
    const bTag = tagOf(btn);
    const bType = String((btn.getAttribute && btn.getAttribute("type")) || (bTag === "button" ? "submit" : "")).toLowerCase();
    const bLabel = clean(
      (btn.getAttribute && btn.getAttribute("aria-label"))
      || btn.innerText
      || btn.textContent
      || btn.value
      || btn.getAttribute("title")
      || ""
    );
    if (!bLabel) continue;
    const inForm = Boolean(btn.closest && btn.closest("form"));
    if (bType === "submit" || inForm || /\b(submit|continue|next|sign\s*in|log\s*in|sign\s*up|register|pay|checkout|place\s*order|confirm|verify|complete|save|apply|book)\b/i.test(bLabel)) {
      const bUid = ensureUid(btn, "button", bLabel);
      submitControls.push({ uid: bUid, label: bLabel, role: "button" });
    }
  }

  return {
    url: String(location.href || ""),
    title: clean(document.title || "", 120),
    fields,
    payment_iframes: paymentIframes,
    submit_controls: submitControls
  };
})
""".strip()


class _StaticFormHTMLParser(HTMLParser):
    """Offline HTML parser producing @u1..@uN form descriptors and submit controls."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[dict[str, Any]] = []
        self._id_texts: dict[str, list[str]] = {}
        self._label_for_texts: dict[str, list[str]] = {}
        self._controls: list[dict[str, Any]] = []
        self._buttons: list[dict[str, Any]] = []
        self._iframes: list[dict[str, Any]] = []
        self._uid_seq = 1

    def _next_uid(self) -> str:
        uid = f"@u{self._uid_seq}"
        self._uid_seq += 1
        return uid

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node: dict[str, Any] = {
            "tag": t,
            "attrs": attr_map,
            "texts": [],
            "legend": None,
            "controls": [],
        }
        self._stack.append(node)

        if "disabled" not in attr_map and attr_map.get("aria-hidden", "").lower() != "true":
            if t in {"input", "select", "textarea"}:
                input_type = attr_map.get("type", "text" if t == "input" else t).strip().lower()
                if t == "input" and input_type in {"submit", "button"}:
                    lbl = _clean_text(attr_map.get("aria-label") or attr_map.get("value") or input_type.title())
                    if lbl:
                        self._buttons.append({"uid": self._next_uid(), "label": lbl, "role": "button"})
                elif not (t == "input" and input_type in _SKIP_INPUT_TYPES):
                    ctrl = self._build_control(t, input_type, attr_map)
                    self._controls.append(ctrl)
                    for anc in self._stack[:-1]:
                        if anc["tag"] == "label":
                            anc["controls"].append(ctrl)
            elif t == "button":
                node["_btn_uid"] = self._next_uid()
            elif t == "iframe":
                src = attr_map.get("src", "").strip()
                origin = normalize_target_origin(src)
                if origin:
                    lbl = _clean_text(attr_map.get("title") or attr_map.get("aria-label") or attr_map.get("name") or origin)
                    self._iframes.append({"uid": self._next_uid(), "label": lbl, "origin": origin})

        if t in _VOID_HTML_TAGS:
            self._finish_node(self._stack.pop())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        t = tag.lower()
        if t not in _VOID_HTML_TAGS and self._stack and self._stack[-1]["tag"] == t:
            self._finish_node(self._stack.pop())

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_HTML_TAGS:
            return
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx]["tag"] == t:
                while len(self._stack) > idx:
                    self._finish_node(self._stack.pop())
                break

    def handle_data(self, data: str) -> None:
        if not data or not self._stack:
            return
        if any(n["tag"] == "option" for n in self._stack):
            return
        for n in self._stack:
            n["texts"].append(data)

    def _finish_node(self, node: dict[str, Any]) -> None:
        t = node["tag"]
        attrs = node["attrs"]
        text = _clean_text(" ".join(node["texts"]))
        elem_id = attrs.get("id", "").strip()
        if elem_id and text and t not in {"input", "select", "textarea", "form", "fieldset", "button"}:
            self._id_texts.setdefault(elem_id, []).append(text)
        if t == "legend" and text:
            for anc in reversed(self._stack):
                if anc["tag"] == "fieldset" and anc["legend"] is None:
                    anc["legend"] = text
                    break
        if t == "label":
            target_for = attrs.get("for", "").strip()
            if target_for and text:
                self._label_for_texts.setdefault(target_for, []).append(text)
            if node["controls"] and text:
                for ctrl in node["controls"]:
                    if not ctrl.get("_wrapped_label"):
                        ctrl["_wrapped_label"] = text
        if t == "button" and node.get("_btn_uid"):
            btype = attrs.get("type", "submit").strip().lower()
            lbl = _clean_text(attrs.get("aria-label") or text or attrs.get("title") or "")
            if lbl and btype != "reset":
                self._buttons.append({"uid": node["_btn_uid"], "label": lbl, "role": "button"})

    def _build_control(self, tag: str, input_type: str, attrs: dict[str, str]) -> dict[str, Any]:
        legends: list[str] = []
        section: str | None = None
        for anc in self._stack[:-1]:
            if anc["tag"] == "fieldset" and anc.get("legend"):
                legends.append(anc["legend"])
                sec = _detect_section_from_text(anc["legend"])
                if sec:
                    section = sec
            else:
                anc_attrs = anc["attrs"]
                hint = " ".join(
                    v
                    for k in ("id", "class", "data-section", "aria-label")
                    if (v := anc_attrs.get(k, ""))
                )
                if hint and section is None:
                    section = _detect_section_from_text(hint)
        uid = self._next_uid()
        has_val = bool(
            tag == "input"
            and input_type not in {"checkbox", "radio"}
            and attrs.get("value", "").strip()
        )
        return {
            "uid": uid,
            "id": attrs.get("id", "").strip(),
            "tag": tag,
            "type": input_type,
            "name": attrs.get("name", "").strip(),
            "autocomplete": attrs.get("autocomplete", "").strip(),
            "role": attrs.get("role", "").strip() or ("combobox" if tag == "select" else (input_type if input_type in {"checkbox", "radio"} else "textbox")),
            "aria_label": attrs.get("aria-label", "").strip(),
            "aria_labelledby": attrs.get("aria-labelledby", "").strip(),
            "placeholder": attrs.get("placeholder", "").strip(),
            "required": "required" in attrs or attrs.get("aria-required", "").lower() == "true",
            "maxlength": attrs.get("maxlength", "").strip(),
            "inputmode": attrs.get("inputmode", "").strip(),
            "validation_error": attrs.get("aria-invalid", "").lower() == "true",
            "page_default": has_val,
            "legends": legends,
            "section": section,
            "_wrapped_label": "",
        }

    def build_raw_payload(self) -> dict[str, Any]:
        fields: list[dict[str, Any]] = []
        for ctrl in self._controls:
            cid = ctrl["id"]
            explicit_parts: list[str] = []
            if cid and cid in self._label_for_texts:
                explicit_parts.append(" ".join(self._label_for_texts[cid]))
            elif ctrl["_wrapped_label"]:
                explicit_parts.append(ctrl["_wrapped_label"])
            labelledby = ""
            if ctrl["aria_labelledby"]:
                refs = [
                    " ".join(self._id_texts[r])
                    for r in ctrl["aria_labelledby"].split()
                    if r in self._id_texts
                ]
                labelledby = _clean_text(" ".join(refs))
            legend_text = _clean_text(" ".join(ctrl["legends"]))
            label = (
                labelledby
                or _clean_text(ctrl["aria_label"])
                or _clean_text(" ".join(explicit_parts))
                or _clean_text(ctrl["placeholder"])
                or legend_text
                or ctrl["name"]
                or cid
                or ctrl["uid"]
            )
            raw_item: dict[str, Any] = {
                "uid": ctrl["uid"],
                "field_id": cid or ctrl["name"] or ctrl["uid"],
                "label": label,
                "required": ctrl["required"],
                "name": ctrl["name"],
                "autocomplete": ctrl["autocomplete"],
                "type": ctrl["type"],
                "role": ctrl["role"],
                "aria_label": ctrl["aria_label"],
                "placeholder": ctrl["placeholder"],
                "inputmode": ctrl["inputmode"],
                "maxlength": ctrl["maxlength"],
                "section": ctrl["section"] or "",
                "group_legend": legend_text,
                "validation_error": ctrl["validation_error"],
                "page_default": ctrl["page_default"],
            }
            cleaned = _sanitize_descriptor(raw_item)
            if cleaned:
                fields.append(cleaned)
        return {
            "fields": fields,
            "payment_iframes": self._iframes,
            "submit_controls": self._buttons,
        }


def extract_form_metadata_from_html(
    html: str,
    *,
    target_origin: str | None = None,
) -> dict[str, Any]:
    """Parse static HTML into @uid-annotated, value-free form descriptors."""
    parser = _StaticFormHTMLParser()
    parser.feed(html)
    parser.close()
    payload = parser.build_raw_payload()
    if target_origin:
        payload["url"] = target_origin
    return payload


def extract_form_metadata_from_snapshot(
    snapshot: str,
    *,
    target_origin: str | None = None,
) -> dict[str, Any]:
    """Parse an fmu @uid text snapshot (or diff) into value-free form descriptors."""
    fields: list[dict[str, Any]] = []
    payment_iframes: list[dict[str, Any]] = []
    submit_controls: list[dict[str, Any]] = []
    active_section: str | None = None

    for raw_line in snapshot.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "=", "!")):
            continue
        m = _SNAPSHOT_LINE_RE.match(line)
        if not m:
            continue
        diff_op, uid, role_tok, quoted_label, tail = m.groups()
        if diff_op == "-":
            continue
        tail_str = tail or ""
        if "[disabled]" in tail_str.lower():
            continue

        role_low = role_tok.lower()
        label = _clean_text(quoted_label or "")
        if role_low == "heading" and label:
            sec_heading = _detect_section_from_text(label)
            if sec_heading:
                active_section = sec_heading
            continue

        if role_low == "iframe":
            orig_m = _ORIGIN_ATTR_RE.search(tail_str)
            iframe_origin = orig_m.group(1).strip() if orig_m else ""
            payment_iframes.append(
                {
                    "uid": uid.lower(),
                    "label": label or iframe_origin or "iframe",
                    "origin": iframe_origin,
                }
            )
            continue

        if role_low == "button":
            if label and _has_term(label, _SUBMIT_BUTTON_TERMS):
                submit_controls.append({"uid": uid.lower(), "label": label, "role": "button"})
            continue

        input_type = ""
        norm_role = ""
        if role_low.startswith("input:"):
            input_type = role_low.split(":", 1)[1].strip() or "text"
            if input_type in _SKIP_INPUT_TYPES:
                continue
            norm_role = input_type if input_type in {"checkbox", "radio"} else "textbox"
        elif role_low in {"textbox", "searchbox"}:
            input_type = "text"
            norm_role = role_low
        elif role_low in {"select", "combobox"}:
            input_type = "select"
            norm_role = "combobox"
        elif role_low in {"checkbox", "radio", "switch"}:
            input_type = "checkbox" if role_low == "switch" else role_low
            norm_role = role_low
        else:
            continue

        val_m = _VAL_ATTR_RE.search(tail_str)
        raw_val = val_m.group(1).strip() if val_m else ""
        has_default = False
        if raw_val:
            low_val = raw_val.lower()
            if input_type in {"checkbox", "radio"}:
                has_default = False
            elif input_type == "select":
                has_default = low_val not in _SELECT_PLACEHOLDER_VALUES
            else:
                has_default = True

        raw_desc: dict[str, Any] = {
            "uid": uid.lower(),
            "field_id": uid.lower(),
            "label": label or uid.lower(),
            "type": input_type,
            "role": norm_role,
            "page_default": has_default,
        }
        if active_section:
            raw_desc["section"] = active_section
        cleaned = _sanitize_descriptor(raw_desc)
        if cleaned:
            fields.append(cleaned)

    out: dict[str, Any] = {
        "fields": fields,
        "payment_iframes": payment_iframes,
        "submit_controls": submit_controls,
    }
    if target_origin:
        out["url"] = target_origin
    return out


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
    if hasattr(source, "evalValue") and callable(source.evalValue):
        js_arg = json.dumps({"selector": selector or ""})
        raw = source.evalValue(f"({LIVE_DOM_EXTRACT_JS})({js_arg})", maxChars=0)
        if isinstance(raw, str):
            raw = json.loads(raw)
        if isinstance(raw, dict):
            if not raw.get("url") and hasattr(source, "url"):
                live_u = source.url() if callable(source.url) else str(source.url)
                raw["url"] = live_u
            return raw
        raise RuntimeError(f"Unexpected form extraction response from tab: {type(raw).__name__}")

    if isinstance(source, dict):
        return dict(source)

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

    resolved_origin = normalize_target_origin(target_origin or raw.get("url"))
    otp_fields: list[dict[str, Any]] = []
    credential_fields: list[dict[str, Any]] = []
    financial_fields: list[dict[str, Any]] = []
    has_signup_or_change = False
    ordinary_count = 0
    consent_count = 0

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
        if is_cred:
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
    explicit_purpose = _clean_text(purpose, 80) if purpose else ""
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
    match_args: dict[str, Any] = {"fields": list(fields)}
    if resolved_origin and eff_purpose:
        match_args["target_origin"] = resolved_origin
        match_args["purpose"] = eff_purpose

    otp_tool_args: dict[str, Any] = {"max_age_seconds": 300}
    if resolved_origin:
        otp_tool_args["target_origin"] = resolved_origin
    if eff_purpose:
        otp_tool_args["purpose"] = eff_purpose

    otp_handoff: dict[str, Any] = {
        "detected": bool(otp_fields),
        "split_digits": bool(split_otp_boxes),
        "fields": otp_fields,
        "recommended_tools": (
            ["request_messages_auth_code", "request_auth_code_for_recipient"]
            if otp_fields
            else []
        ),
        "tool_args": otp_tool_args if otp_fields else {},
    }

    credential_handoff: dict[str, Any] = {
        "detected": bool(credential_fields),
        "mode": "signup_or_change" if has_signup_or_change else ("login" if credential_fields else "none"),
        "fields": credential_fields,
        "recommended_tools": (
            ["generate_and_store_password", "write_records"]
            if has_signup_or_change
            else (["match_credentials", "request_credential"] if credential_fields else [])
        ),
    }

    financial_handoff: dict[str, Any] = {
        "detected": has_financial,
        "fields": financial_fields,
        "hosted_iframes": payment_iframes,
        "recommended_tools": (
            ["match_financial_records", "request_financial_fields"] if has_financial else []
        ),
    }

    purpose_low = (eff_purpose or "").lower()
    routine_login_only = bool(
        credential_fields
        and not has_signup_or_change
        and ordinary_count == 0
        and consent_count == 0
        and not has_financial
        and purpose_low not in {"signup", "register", "checkout", "payment", "account_change", "password_change"}
    )
    gate_required = not routine_login_only
    submit_uids = [c["uid"] for c in submit_controls if c.get("uid")]

    confirmation_gate: dict[str, Any] = {
        "required": gate_required,
        "routine_login_only": routine_login_only,
        "financial_confirmation_mandatory": has_financial,
        "must_confirm_before_click": submit_uids if gate_required else [],
        "policy": (
            "Routine saved website sign-in is authorized by the user's request."
            if routine_login_only
            else "Stop immediately before clicking external submit/purchase/account-change controls; confirm exact target_origin, purpose, selected fields, and side effect with the user."
        ),
    }

    return JsonDict(
        {
            "target_origin": resolved_origin,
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
        if "value" in raw_val:
            inner = raw_val["value"]
            return None if inner is None else str(inner)
        if "code" in raw_val:
            inner_c = raw_val["code"]
            return None if inner_c is None else str(inner_c)
    return str(raw_val)


def build_autofill_steps(
    rows_or_plan: dict[str, Any] | list[dict[str, Any]],
    values: dict[str, Any] | None = None,
    *,
    otp_code: str | dict[str, Any] | None = None,
    otp_uid: str | None = None,
    submit_uids: set[str] | list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build batched fill/select steps from matched rows + values while refusing submit/consent clicks."""
    raw_vals = dict(values or {})
    if (
        isinstance(raw_vals.get("fields"), dict)
        and set(raw_vals.keys()) <= {"fields", "target_origin", "purpose", "group_id", "bundle_id"}
    ):
        val_map: dict[str, Any] = dict(raw_vals["fields"])
    else:
        val_map = raw_vals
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
            raise ValueError(
                f"Refusing to target submit control {raw_k!r} during autofill preparation; "
                "pause for user confirmation before external submission."
            )

    steps: list[dict[str, Any]] = []
    seen_uids: set[str] = set()

    for row in rows:
        if not isinstance(row, dict):
            continue
        hints = row.get("locator_hints") if isinstance(row.get("locator_hints"), dict) else {}
        raw_uid = row.get("uid") or hints.get("uid") or (
            row.get("field_id") if _UID_TOKEN_RE.fullmatch(str(row.get("field_id") or "")) else ""
        )
        uid = str(raw_uid or "").strip().lower()
        if not uid or not _UID_TOKEN_RE.fullmatch(uid) or uid in seen_uids:
            continue
        role_low = str(row.get("role") or hints.get("role") or "").lower()
        type_low = str(row.get("type") or hints.get("type") or "").lower()
        status_low = str(row.get("status") or "").lower()

        if uid in blocked_submit_uids or role_low == "button" or type_low in {"submit", "button"}:
            raise ValueError(
                f"Refusing to auto-trigger button/submit control {uid}; "
                "pause for user confirmation before external submission."
            )
        if row.get("consent") is True or status_low == "consent":
            if uid in val_map or row.get("field_id") in val_map:
                raise ValueError(
                    f"Refusing to auto-check consent control {uid}; consent requires explicit user decision."
                )
            continue

        matched_ids = row.get("matched_field_ids") if isinstance(row.get("matched_field_ids"), list) else []
        lookup_keys: list[str] = []
        for candidate_key in (
            uid,
            *(str(fid) for fid in matched_ids if fid),
            str(row.get("field_id") or ""),
            str(row.get("semantic") or ""),
            str(row.get("name") or hints.get("name") or ""),
        ):
            if candidate_key and candidate_key not in lookup_keys:
                lookup_keys.append(candidate_key)

        chosen_val: str | None = None
        for k in lookup_keys:
            if k in val_map:
                unwrapped = _unwrap_autofill_value(val_map[k])
                if unwrapped is not None:
                    chosen_val = unwrapped
                    break
        if chosen_val is None:
            continue

        op = "select" if (type_low == "select" or role_low in {"select", "combobox"}) else "fill"
        steps.append({"op": op, "uid": uid, "value": chosen_val})
        seen_uids.add(uid)

    if otp_code is not None:
        unwrapped_otp = _unwrap_autofill_value(otp_code)
        clean_otp = (unwrapped_otp or "").strip()
        if clean_otp:
            if otp_uid:
                norm_otp_uid = str(otp_uid).strip().lower()
                if norm_otp_uid in blocked_submit_uids:
                    raise ValueError(f"Refusing to target submit control {otp_uid!r} as otp_uid")
                if norm_otp_uid and norm_otp_uid not in seen_uids:
                    steps.append({"op": "fill", "uid": norm_otp_uid, "value": clean_otp})
                    seen_uids.add(norm_otp_uid)
                return steps
            otp_fields = list((otp_info or {}).get("fields") or [])
            if not otp_fields:
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    r_hints = r.get("locator_hints") if isinstance(r.get("locator_hints"), dict) else {}
                    merged_r = {**r_hints, **r}
                    if str(r.get("status") or "").lower() == "transient" or _is_otp_descriptor(merged_r):
                        otp_fields.append(merged_r)
            if (otp_info or {}).get("split_digits") and len(otp_fields) >= len(clean_otp):
                for ch, box in zip(clean_otp, otp_fields):
                    b_uid = str(box.get("uid") or "").lower()
                    if b_uid and b_uid not in seen_uids:
                        steps.append({"op": "fill", "uid": b_uid, "value": ch})
                        seen_uids.add(b_uid)
            elif otp_fields:
                first_uid = str(otp_fields[0].get("uid") or "").lower()
                if first_uid and first_uid not in seen_uids:
                    steps.append({"op": "fill", "uid": first_uid, "value": clean_otp})
                    seen_uids.add(first_uid)

    return steps
