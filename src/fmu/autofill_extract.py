# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""DOM, static HTML, and @uid snapshot form-metadata extractors for Agent Autofill."""

from __future__ import annotations

from html.parser import HTMLParser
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
    if not raw or raw.lower() == "null" or raw.lower().startswith(("about:", "data:", "javascript:", "blob:", "chrome:")):
        return None
    try:
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if scheme not in {"http", "https"} or not host:
            return None
        # Chrome preserves a trailing dot and uses non-transitional UTS #46.
        if not host.isascii():
            import idna

            host = idna.encode(host, uts46=True).decode("ascii")
        port = parsed.port
    except (ValueError, UnicodeError):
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
    const rootNode = (el.getRootNode && el.getRootNode()) || document;
    const parts = [];
    for (const id of raw.split(/\s+/)) {
      if (!id) continue;
      let ref = null;
      if (rootNode && typeof rootNode.getElementById === "function") {
        ref = rootNode.getElementById(id);
      }
      if (!ref && rootNode && rootNode !== document && typeof rootNode.querySelector === "function") {
        try {
          ref = rootNode.querySelector(`#${CSS.escape(id)}`);
        } catch (_) {}
      }
      if (!ref) ref = document.getElementById(id);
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
        const rootNode = (el.getRootNode && el.getRootNode()) || document;
        const escapedId = CSS.escape(el.id);
        const lbl = (rootNode && typeof rootNode.querySelector === "function"
          ? rootNode.querySelector(`label[for="${escapedId}"]`)
          : null) || document.querySelector(`label[for="${escapedId}"]`);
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
  const formFields = {};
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
    if (store?.waitDocument) formFields[uid] = window.__fmu.fieldIdentity(el);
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
    formDocument: store?.waitDocument,
    documentToken: store?.waitDocument,
    formFields,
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
