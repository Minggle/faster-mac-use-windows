# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""In-page JavaScript runtime bundles for Faster Mac Use browser tabs and cross-origin iframe probes."""

from __future__ import annotations

from .autofill_extract import LIVE_DOM_EXTRACT_JS

# [3.5] Zero-overhead single-injection stealth anti-detection patch (cached static JS).
# Uses a non-enumerable guard on EventTarget.prototype (invisible to window key scans)
# and guarantees navigator.webdriver === false (matching real Chrome; undefined is a bot signal).
STEALTH_PATCH_JS = r"""(() => {
  try {
    if (EventTarget.prototype.__lsn) return;
    Object.defineProperty(EventTarget.prototype, "__lsn", {
      value: 1,
      enumerable: false,
      configurable: false,
      writable: false
    });
    const navProto = Object.getPrototypeOf(navigator);
    if (navProto) {
      Object.defineProperty(navProto, "webdriver", {
        get: () => false,
        configurable: true,
        enumerable: true
      });
    }
    if (typeof window.chrome === "undefined") {
      Object.defineProperty(window, "chrome", {
        value: { runtime: {}, app: { isInstalled: false } },
        configurable: true,
        enumerable: true
      });
    } else if (window.chrome && typeof window.chrome.runtime === "undefined") {
      window.chrome.runtime = {};
    }
    if (Array.isArray(navigator.languages) && navigator.languages.length === 0) {
      Object.defineProperty(navProto, "languages", {
        get: () => ["en-US", "en"],
        configurable: true
      });
    }
  } catch (_) {}
})();"""

_UID_BOXES_JS = """uids => {
  const out = {};
  const store = window.__fmuStore;
  if (!store) return out;
  for (const uid of uids) {
    const ref = store.uidToRef.get(uid);
    const el = ref && ref.deref();
    if (!el || !el.isConnected || !el.getBoundingClientRect) continue;
    const r = el.getBoundingClientRect();
    out[uid] = [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];
  }
  return out;
}"""


_IFRAME_PROBE_JS = r"""(arg) => {
  const isEditable = (el) => {
    if (!el || el.disabled || el.readOnly) return false;
    const tag = (el.tagName || "").toLowerCase();
    if (tag === "textarea") return true;
    if (tag === "input") {
      const tp = String(el.type || "text").toLowerCase();
      return !["hidden", "checkbox", "radio", "button", "submit", "reset", "file", "image"].includes(tp);
    }
    const ce = el.getAttribute && el.getAttribute("contenteditable");
    return Boolean(el.isContentEditable || ce === "true" || ce === "" || ce === "plaintext-only");
  };
  const isVisibleEditable = (el) => {
    if (!isEditable(el)) return false;
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== "none" && st.visibility !== "hidden";
  };
  const focusedElement = () => {
    let el = document.activeElement;
    while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement;
    return el;
  };
  const a = focusedElement();
  let fallback = null;
  const findFirstEditableDeep = (root) => {
    const sel = "input:not([type='hidden']):not([type='checkbox']):not([type='radio']):not([type='button']):not([type='submit']):not([type='reset']):not([type='file']):not([type='image']), textarea, [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only']";
    const list = root.querySelectorAll ? Array.from(root.querySelectorAll(sel)) : [];
    for (const cand of list) {
      if (isVisibleEditable(cand)) return cand;
      if (!fallback && isEditable(cand)) fallback = cand;
    }
    const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (let i = 0; i < all.length; i++) {
      if (all[i].shadowRoot) {
        const inner = findFirstEditableDeep(all[i].shadowRoot);
        if (inner) return inner;
      }
    }
    return null;
  };
  let frameIndex = -1;
  try {
    if (window.parent === window.top) {
      for (let k = 0; k < window.top.length; k++) {
        if (window.top[k] === window) { frameIndex = k; break; }
      }
    }
  } catch (_) {}
  const hasFocus = Boolean(document.hasFocus && document.hasFocus());
  const activeIsEditable = isEditable(a);
  const target = activeIsEditable ? a : (findFirstEditableDeep(document) || fallback);
  if (!target) {
    return { matched: false, frameIndex, hasFocus, activeIsEditable };
  }
  const readVal = () => (
    "value" in target && target.value !== undefined && typeof target.value === "string"
      ? target.value
      : String(target.innerText || target.textContent || "")
  );
  if (arg.action === "probe") {
    return {
      matched: true,
      frameIndex,
      hasFocus,
      activeIsEditable,
      curLen: readVal().length
    };
  }
  if (arg.action === "focus_and_select" || arg.action === "force_clear") {
    try { target.focus({ preventScroll: true }); } catch (_) { try { target.focus(); } catch (_) {} }
    if (focusedElement() !== target) {
      return { matched: true, frameIndex, hasFocus, activeIsEditable: false, curLen: readVal().length };
    }
  }
  if (arg.action === "focus_and_select") {
    try {
      if (typeof target.select === "function") {
        target.select();
      } else if (window.getSelection && document.createRange) {
        const range = document.createRange();
        range.selectNodeContents(target);
        const selObj = window.getSelection();
        if (selObj) { selObj.removeAllRanges(); selObj.addRange(range); }
      }
    } catch (_) {}
    return {
      matched: true,
      frameIndex,
      hasFocus: Boolean(document.hasFocus && document.hasFocus()),
      activeIsEditable: focusedElement() === target,
      curLen: readVal().length
    };
  }
  if (arg.action === "force_clear") {
    const tag = (target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea") {
      const proto = tag === "textarea" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const desc = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
      try {
        if (desc && desc.set) desc.set.call(target, "");
        else target.value = "";
      } catch (_) { target.value = ""; }
    } else {
      target.textContent = "";
    }
    target.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "deleteContentBackward", data: null }));
    target.dispatchEvent(new Event("change", { bubbles: true }));
    return {
      matched: true,
      frameIndex,
      hasFocus: Boolean(document.hasFocus && document.hasFocus()),
      activeIsEditable: focusedElement() === target,
      curLen: readVal().length
    };
  }
  const actual = readVal();
  const normActual = actual.replace(/[\s\-/]+/g, "");
  const fnv = (s) => {
    let h = 0x811c9dc5;
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h.toString(16).padStart(8, "0");
  };
  const exactMatch = fnv(actual) === arg.expectedHash && actual.length === arg.expectedLen;
  const normMatch = fnv(normActual) === arg.expectedNormHash && normActual.length === arg.expectedNormLen;
  const bulletMasked = normActual.length > 0 && /^[•*]+$/.test(normActual) && normActual.length === arg.expectedNormLen;
  return {
    matched: true,
    frameIndex,
    hasFocus,
    activeIsEditable,
    curLen: actual.length,
    actualNormLen: normActual.length,
    masked_unverifiable: bulletMasked,
    verified: !bulletMasked && (exactMatch || normMatch)
  };
}"""


_FMU_RUNTIME_VERSION = "1.1.0"

IN_PAGE_RUNTIME_JS = r"""
(() => {
  const FMU_RUNTIME_VERSION = "1.1.0";
  if (window.__fmu && window.__fmu.version === FMU_RUNTIME_VERSION && window.__fmu.formTargets && window.__fmu.verify && window.__fmu.visualBatch && window.__fmu.prepareAutofill) return true;

  const store = window.__fmuStore || (window.__fmuStore = {
    elToUid: new WeakMap(),
    elToStableLabel: new WeakMap(),
    uidToRef: new Map(),
    uidToMeta: new Map(),
    agentStates: new Map(),
    virtualTools: new Map(),
    ocrTargets: new Map(),
    waiters: new Set(),
    nextUid: 1,
    strictCsp: false,
    mutationSeq: 1,
    observerAttached: false,
    waiterObserverAttached: false,
    navListenerAttached: false,
    navigating: false
  });
  const elToUid = store.elToUid;
  const elToStableLabel = store.elToStableLabel;
  const uidToRef = store.uidToRef;
  const uidToMeta = store.uidToMeta || (store.uidToMeta = new Map());
  const agentStates = store.agentStates;
  const virtualTools = store.virtualTools;
  store.waitDocument ||= Math.random().toString(36).slice(2);
  const ocrTargets = store.ocrTargets;
  const waiters = store.waiters || (store.waiters = new Set());

  function notifyWaiters() {
    if (waiters.size === 0) return;
    for (const fn of Array.from(waiters)) {
      try { fn(); } catch (_) {}
    }
  }

  function tagOf(el) {
    return (el && typeof el.tagName === "string") ? el.tagName.toLowerCase() : "";
  }

  function getShadowRoot(el) {
    const sr = el && (el.shadowRoot || el._sr || el._shadowRoot || el.__shadowRoot);
    return (sr && !isOverlay(el) && typeof sr.querySelectorAll === "function" && (sr.nodeType === 11 || sr.nodeType === 1)) ? sr : null;
  }

  function queryAllDeep(sel, root = document) {
    const base = root.querySelectorAll(sel);
    const all = root.querySelectorAll("*");
    let extra = null;
    const ownSr = getShadowRoot(root);
    if (ownSr) {
      extra = Array.from(base).filter(n => n && n.nodeType === 1);
      const ownSub = queryAllDeep(sel, ownSr);
      for (let j = 0; j < ownSub.length; j++) {
        if (ownSub[j] && ownSub[j].nodeType === 1) extra.push(ownSub[j]);
      }
    }
    for (let i = 0; i < all.length; i++) {
      const sr = getShadowRoot(all[i]);
      if (sr) {
        if (!extra) extra = Array.from(base).filter(n => n && n.nodeType === 1);
        const sub = queryAllDeep(sel, sr);
        for (let j = 0; j < sub.length; j++) {
          if (sub[j] && sub[j].nodeType === 1) extra.push(sub[j]);
        }
      }
    }
    return extra || base;
  }

  function queryOneDeep(sel, root = document) {
    const hit = root.querySelector ? root.querySelector(sel) : null;
    if (hit) return hit;
    const ownSr = getShadowRoot(root);
    if (ownSr && ownSr.querySelector) {
      const ownHit = queryOneDeep(sel, ownSr);
      if (ownHit) return ownHit;
    }
    const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (let i = 0; i < all.length; i++) {
      const sr = getShadowRoot(all[i]);
      if (sr && sr.querySelector) {
        const sub = queryOneDeep(sel, sr);
        if (sub) return sub;
      }
    }
    return null;
  }

  function getAgentState(agentId = "default") {
    const key = String(agentId || "default");
    let st = agentStates.get(key);
    if (!st) {
      st = {
        agent: key,
        lastSnapSeq: -1,
        lastLinesByUid: new Map(),
        lastCrc: "00000000",
        lastQuery: "",
        lastFoldTables: true,
        lastFullPage: false,
        cursor: { agent: key, x: 0, y: 0, uid: "", label: "", op: "init" }
      };
      agentStates.set(key, st);
    }
    return st;
  }

  function resetAgent(agentId) {
    if (!agentId || agentId === "all") {
      agentStates.clear();
    } else {
      agentStates.delete(String(agentId));
    }
    return true;
  }

  function registerVirtualTools(tools) {
    if (!tools) return 0;
    const list = Array.isArray(tools) ? tools : Object.values(tools);
    for (const t of list) {
      if (t?.name && Array.isArray(t.guardedSteps)) {
        virtualTools.delete(String(t.name));
      } else if (t && t.name && Array.isArray(t.steps)) {
        virtualTools.set(String(t.name), {
          name: String(t.name),
          description: String(t.description || ""),
          steps: t.steps
        });
      }
    }
    return virtualTools.size;
  }

  function registerOcrTargets(items) {
    ocrTargets.clear();
    if (Array.isArray(items)) {
      let idx = 1;
      for (const item of items) {
        if (!item || !item.label) continue;
        const uid = item.uid || ("@ocr" + (idx++));
        ocrTargets.set(uid, {
          uid,
          label: String(item.label),
          x: Math.round(Number(item.x || 0)),
          y: Math.round(Number(item.y || 0)),
          w: Math.round(Number(item.w || 0)),
          h: Math.round(Number(item.h || 0)),
          canvasUid: String(item.canvasUid || "")
        });
      }
    }
    store.mutationSeq++;
    return ocrTargets.size;
  }

  function resolveOcrTarget(target) {
    if (!target || ocrTargets.size === 0) return null;
    const t = String(target).trim();
    if (t.startsWith("@ocr")) {
      return ocrTargets.get(t) || null;
    }
    const lower = t.toLowerCase();
    for (const item of ocrTargets.values()) {
      if (item.label.toLowerCase() === lower) return item;
    }
    for (const item of ocrTargets.values()) {
      if (item.label.toLowerCase().includes(lower)) return item;
    }
    return null;
  }

  function dispatchCanvasClick(ocrItem) {
    const x = ocrItem.x;
    const y = ocrItem.y;
    const targetEl = (ocrItem.canvasUid && resolveEl(ocrItem.canvasUid))
      || document.elementFromPoint(x, y)
      || document.querySelector("canvas")
      || document.body;
    if (!targetEl) return false;
    const evInit = {
      bubbles: true,
      cancelable: true,
      view: window,
      clientX: x,
      clientY: y,
      screenX: x,
      screenY: y,
      button: 0,
      buttons: 1
    };
    targetEl.dispatchEvent(new PointerEvent("pointerdown", evInit));
    targetEl.dispatchEvent(new MouseEvent("mousedown", evInit));
    targetEl.dispatchEvent(new PointerEvent("pointerup", evInit));
    targetEl.dispatchEvent(new MouseEvent("mouseup", evInit));
    targetEl.dispatchEvent(new MouseEvent("click", evInit));
    store.mutationSeq++;
    return true;
  }

  if (!store.observerAttached) {
    const observer = new MutationObserver(records => {
      if (!pageChanged(records)) return;
      if (marks.size) positionMarks();
      store.mutationSeq++;
      notifyWaiters();
    });
    if (document.documentElement) {
      observer.observe(document.documentElement, {
        subtree: true,
        childList: true,
        attributes: true,
        characterData: true
      });
    }
    window.addEventListener("input", () => { store.mutationSeq++; notifyWaiters(); }, true);
    window.addEventListener("change", () => { store.mutationSeq++; notifyWaiters(); }, true);
    store.observerAttached = true;
    store.waiterObserverAttached = true;
  } else if (!store.waiterObserverAttached) {
    const wObs = new MutationObserver(records => { if (pageChanged(records)) notifyWaiters(); });
    if (document.documentElement) {
      wObs.observe(document.documentElement, {
        subtree: true,
        childList: true,
        attributes: true,
        characterData: true
      });
    }
    window.addEventListener("popstate", () => { store.mutationSeq++; notifyWaiters(); }, true);
    window.addEventListener("hashchange", () => { store.mutationSeq++; notifyWaiters(); }, true);
    store.waiterObserverAttached = true;
  }

  if (!store.navListenerAttached) {
    const markNavigating = () => { store.navigating = true; notifyWaiters(); };
    window.addEventListener("beforeunload", markNavigating, true);
    window.addEventListener("pagehide", markNavigating, true);
    window.addEventListener("popstate", () => { store.mutationSeq++; notifyWaiters(); }, true);
    window.addEventListener("hashchange", () => { store.mutationSeq++; notifyWaiters(); }, true);
    store.navListenerAttached = true;
  }

  if (!window.__fmuBlobRevokeHooked && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
    try {
      window.__fmuBlobRevokeHooked = true;
      const origRevoke = URL.revokeObjectURL.bind(URL);
      const pendingRevokes = (window.__fmuPendingBlobRevokes = window.__fmuPendingBlobRevokes || new Map());
      const scheduleDeferredRevoke = (u) => {
        const prev = pendingRevokes.get(u);
        if (prev && prev.timer) clearTimeout(prev.timer);
        const timer = setTimeout(() => {
          const cache = window.__fmuBlobCache;
          const active = window.__fmuActiveBlobReads;
          if ((cache && cache.has(u)) || (active && (active.get(u) || 0) > 0)) {
            scheduleDeferredRevoke(u);
            return;
          }
          pendingRevokes.delete(u);
          try { origRevoke(u); } catch (_) {}
        }, 15000);
        pendingRevokes.set(u, { orig: origRevoke, timer });
      };
      window.__fmuReleaseBlob = function(u) {
        if (window.__fmuBlobCache) window.__fmuBlobCache.delete(u);
        if (window.__fmuActiveBlobReads) window.__fmuActiveBlobReads.delete(u);
        const pending = pendingRevokes.get(u);
        if (pending) {
          if (pending.timer) clearTimeout(pending.timer);
          pendingRevokes.delete(u);
          try { pending.orig(u); } catch (_) {}
        }
      };
      URL.revokeObjectURL = function(u) {
        if (typeof u === "string" && u.startsWith("blob:")) {
          scheduleDeferredRevoke(u);
          return;
        }
        return origRevoke(u);
      };
    } catch (_) {}
  }

  function crc32(str) {
    let crc = 0xFFFFFFFF;
    for (let i = 0; i < str.length; i++) {
      crc ^= str.charCodeAt(i) & 0xFF;
      for (let j = 0; j < 8; j++) {
        crc = (crc >>> 1) ^ (0xEDB88320 & -(crc & 1));
      }
    }
    return ((crc ^ 0xFFFFFFFF) >>> 0).toString(16).padStart(8, "0");
  }

  function getUid(el) {
    let uid = elToUid.get(el);
    if (!uid) {
      uid = "@u" + (store.nextUid++);
      elToUid.set(el, uid);
    }
    uidToRef.set(uid, new WeakRef(el));
    return uid;
  }

  function isContentEditableEl(el) {
    if (!el || !el.getAttribute) return false;
    const ce = el.getAttribute("contenteditable");
    return Boolean(
      el.isContentEditable
      || ce === "true"
      || ce === "plaintext-only"
      || (ce === "" && el.hasAttribute("contenteditable"))
    );
  }

  function getCandidateAliases(el) {
    const aliases = [getLabel(el)];
    if (el && el.getAttribute) {
      for (const attr of ["aria-label", "placeholder", "data-placeholder", "aria-placeholder", "data-testid", "name", "title", "id"]) {
        const v = el.getAttribute(attr);
        if (v) aliases.push(cleanStr(v));
      }
      if (el.parentElement && el.parentElement.closest) {
        const anc = el.parentElement.closest("[aria-label], [data-placeholder], [aria-placeholder], [data-testid]");
        if (anc) {
          for (const attr of ["aria-label", "data-placeholder", "aria-placeholder", "data-testid"]) {
            const v = anc.getAttribute(attr);
            if (v) aliases.push(cleanStr(v));
          }
        }
      }
    }
    return aliases.filter(Boolean).map(s => s.toLowerCase());
  }

  const CANDIDATE_SEL = "button, a, input, select, textarea, canvas, iframe, [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only'], [role], label, h1, h2, h3, [data-testid], [data-placeholder], [aria-placeholder]";

  function getSearchCandidates() {
    const base = Array.from(queryAllDeep(CANDIDATE_SEL));
    const baseSet = new Set(base);
    const extras = collectInteractivePointerElements(baseSet, 60);
    for (let i = 0; i < extras.length; i++) base.push(extras[i]);
    return base;
  }

  const PRIMARY_INTERACTIVE_ROLES = new Set([
    "button", "link", "menuitem", "menuitemcheckbox", "menuitemradio",
    "tab", "option", "switch", "checkbox", "radio"
  ]);
  const SECONDARY_INTERACTIVE_ROLES = new Set([
    "textbox", "searchbox", "combobox", "listbox", "slider",
    "spinbutton", "treeitem", "select"
  ]);
  const STATIC_NONINTERACTIVE_ROLES = new Set([
    "heading", "paragraph", "text", "status", "alert", "img",
    "figure", "banner", "main", "region", "note", "presentation", "none"
  ]);

  function interactiveClickRank(el) {
    if (!el || el.nodeType !== 1) return 0;
    const tag = tagOf(el);
    const explicitRole = String((el.getAttribute && el.getAttribute("role")) || "").trim().toLowerCase();
    const role = explicitRole || getRole(el);
    if (PRIMARY_INTERACTIVE_ROLES.has(role)) return 3;
    if (tag === "button" || tag === "summary") return 3;
    if (tag === "a" && (el.hasAttribute("href") || explicitRole === "button" || explicitRole === "link")) return 3;
    if (tag === "input") {
      const tp = String(el.getAttribute("type") || "text").toLowerCase();
      if (tp === "submit" || tp === "button" || tp === "reset" || tp === "checkbox" || tp === "radio") return 3;
      if (tp !== "hidden") return 2;
    }
    if (SECONDARY_INTERACTIVE_ROLES.has(role) || tag === "select" || tag === "textarea" || isContentEditableEl(el)) return 2;
    if (/^h[1-6]$/.test(tag) || STATIC_NONINTERACTIVE_ROLES.has(role) || tag === "p" || tag === "legend") {
      // Headings/static text only become clickable if they explicitly carry an interactive handler/role
      if (el.onclick || (el.hasAttribute && el.hasAttribute("onclick"))) return 2;
      return 0;
    }
    if (el.onclick || (el.hasAttribute && (el.hasAttribute("onclick") || el.getAttribute("tabindex") === "0"))) return 2;
    try {
      if (window.getComputedStyle(el).cursor === "pointer") return 2;
    } catch (_) {}
    if (tag === "label") return 1;
    return 1;
  }

  function pickBestNamedCandidate(matches) {
    let best = null;
    let bestScore = -1;
    for (const el of matches) {
      const vis = isVisible(el) ? 10 : 0;
      const score = vis + interactiveClickRank(el);
      if (score > bestScore) {
        best = el;
        bestScore = score;
      }
    }
    return best;
  }

  function resolvePlaywrightSelector(sel) {
    const raw = String(sel || "").trim();
    if (!raw) return null;
    const textPrefix = raw.match(/^text\s*=\s*(?:"([^"]+)"|'([^']+)'|(.+))$/i);
    if (textPrefix) {
      const needle = (textPrefix[1] || textPrefix[2] || textPrefix[3] || "").trim().toLowerCase();
      if (!needle) return null;
      const candidates = getSearchCandidates();
      let exactInteractive = null;
      let exactAny = null;
      let partialInteractive = null;
      let partialAny = null;
      const isInteractiveCand = (node) => {
        const tg = tagOf(node);
        const rl = String((node.getAttribute && node.getAttribute("role")) || "").toLowerCase();
        return tg === "button" || tg === "a" || tg === "input" || tg === "select" || tg === "textarea" || tg === "summary"
          || rl === "button" || rl === "link" || rl === "tab" || rl === "menuitem" || rl === "option";
      };
      for (const el of candidates) {
        if (!isVisible(el)) continue;
        const txt = cleanStr(el.innerText || el.textContent || getLabel(el, 200), 400).toLowerCase();
        const aliases = getCandidateAliases(el);
        const valStr = cleanStr(getValue(el), 120).toLowerCase();
        const isExact = txt === needle || aliases.includes(needle) || (valStr && valStr === needle);
        const inter = isInteractiveCand(el);
        if (isExact) {
          if (inter) exactInteractive = el;
          else if (!exactAny) exactAny = el;
          continue;
        }
        const isPart = txt.includes(needle) || aliases.some(a => a.includes(needle));
        if (isPart) {
          if (inter && !partialInteractive) partialInteractive = el;
          else if (!partialAny) partialAny = el;
        }
      }
      return exactInteractive || exactAny || partialInteractive || partialAny;
    }
    if (!/:(?:visible|has-text\(|text\()/i.test(raw)) return null;
    let requireVisible = false;
    let textNeedle = "";
    let baseSel = raw.replace(/:visible\b/gi, () => {
      requireVisible = true;
      return "";
    });
    baseSel = baseSel.replace(/:(?:has-text|text)\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)/gi, (_, d, s, u) => {
      textNeedle = String(d !== undefined ? d : (s !== undefined ? s : (u || ""))).trim().toLowerCase();
      return "";
    }).trim();
    if (!baseSel) baseSel = "*";
    let matches;
    try {
      matches = Array.from(queryAllDeep(baseSel));
    } catch (_) {
      return null;
    }
    let partial = null;
    for (const el of matches) {
      if (requireVisible && !isVisible(el)) continue;
      if (!textNeedle) return el;
      const txt = cleanStr(el.innerText || el.textContent || getLabel(el, 200), 400).toLowerCase();
      if (txt === textNeedle) return el;
      if (!partial && txt.includes(textNeedle)) partial = el;
    }
    return partial;
  }

  function resolveEl(target) {
    if (!target) return null;
    const t = String(target).trim();
    if (t.startsWith("@ocr")) return null;
    if (t.startsWith("@u") || t.startsWith("@e") || t.startsWith("@a")) {
      const norm = "@u" + t.slice(2);
      if (uidToRef.size === 0) {
        collectSnapshot("", 180, true);
      }
      const ref = uidToRef.get(norm);
      if (ref) {
        const el = ref.deref();
        if (el && el.isConnected) return el;
      }
      const meta = uidToMeta.get(norm);
      if (meta && meta.label) {
        const targetLbl = meta.label.toLowerCase();
        const candidates = getSearchCandidates();
        let fallbackMatch = null;
        for (const c of candidates) {
          if (!isVisible(c)) continue;
          const cRole = getRole(c);
          const cLbl = getLabel(c, cRole === "card" ? 140 : 80).toLowerCase();
          const aliases = getCandidateAliases(c);
          if (cLbl === targetLbl || aliases.includes(targetLbl)) {
            if (!meta.role || cRole === meta.role) {
              elToUid.set(c, norm);
              uidToRef.set(norm, new WeakRef(c));
              return c;
            }
            if (!fallbackMatch) fallbackMatch = c;
          }
        }
        if (fallbackMatch) {
          elToUid.set(fallbackMatch, norm);
          uidToRef.set(norm, new WeakRef(fallbackMatch));
          return fallbackMatch;
        }
      }
    }
    const byPw = resolvePlaywrightSelector(t);
    if (byPw) return byPw;
    try {
      const bySel = queryOneDeep(t);
      if (bySel) return bySel;
    } catch (_) {}
    const byId = document.getElementById(t);
    if (byId) return byId;
    const lower = t.toLowerCase();
    const candidates = getSearchCandidates();
    const exactMatches = [];
    const partialMatches = [];
    for (const el of candidates) {
      const aliases = getCandidateAliases(el);
      if (aliases.includes(lower)) {
        exactMatches.push(el);
      } else if (aliases.some(a => a.includes(lower))) {
        partialMatches.push(el);
      }
    }
    if (exactMatches.length > 0) return pickBestNamedCandidate(exactMatches);
    if (partialMatches.length > 0) return pickBestNamedCandidate(partialMatches);
    return null;
  }

  function getEffectiveRect(el) {
    if (!el || !el.getBoundingClientRect) {
      return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0 };
    }
    const rect = el.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) return rect;
    const style = window.getComputedStyle(el);
    if (style.display === "contents" && el.children && el.children.length > 0) {
      let minL = Infinity, minT = Infinity, maxR = -Infinity, maxB = -Infinity;
      const stack = Array.from(el.children);
      while (stack.length > 0) {
        const child = stack.shift();
        if (!child || !child.getBoundingClientRect) continue;
        const cs = window.getComputedStyle(child);
        if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0") continue;
        const cr = child.getBoundingClientRect();
        if (cr.width > 0 && cr.height > 0) {
          if (cr.left < minL) minL = cr.left;
          if (cr.top < minT) minT = cr.top;
          if (cr.right > maxR) maxR = cr.right;
          if (cr.bottom > maxB) maxB = cr.bottom;
        } else if (cs.display === "contents" && child.children && child.children.length > 0) {
          for (let k = 0; k < child.children.length; k++) stack.push(child.children[k]);
        }
      }
      if (minL < Infinity && maxR > minL && maxB > minT) {
        return {
          left: minL,
          top: minT,
          right: maxR,
          bottom: maxB,
          width: maxR - minL,
          height: maxB - minT,
          x: minL,
          y: minT
        };
      }
    }
    return rect;
  }

  function isInClosedDetails(el) {
    let cur = el;
    while (cur && cur !== document.documentElement) {
      const parent = cur.parentElement;
      if (!parent) break;
      if (tagOf(parent) === "details" && !parent.open) {
        let firstSummary = null;
        for (let c = parent.firstElementChild; c; c = c.nextElementSibling) {
          if (tagOf(c) === "summary") {
            firstSummary = c;
            break;
          }
        }
        if (cur !== firstSummary) return true;
      }
      cur = parent;
    }
    return false;
  }

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    if (isOverlay(el) || (el.hasAttribute && el.hasAttribute("data-fmu-cursor"))) return false;
    if (isInClosedDetails(el)) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
    const rect = getEffectiveRect(el);
    return rect.width > 0 && rect.height > 0;
  }

  function cleanStr(s, maxLen = 80) {
    const c = String(s || "").replace(/\s+/g, " ").trim();
    return c.length > maxLen ? c.slice(0, maxLen - 1) + "…" : c;
  }

  function cssEscape(v) {
    const s = String(v);
    return typeof CSS !== "undefined" && typeof CSS.escape === "function"
      ? CSS.escape(s)
      : s.replace(/(["\\])/g, "\\$1");
  }

  const CARD_CLASS_RE = /\b(MuiCard-root|MuiCardActionArea-root|[a-zA-Z0-9_-]*[Cc]ard(?:-root|-container|-item|-box|-body)?|[a-zA-Z0-9_-]*[Rr]ate-?(?:card|box|option|tile)|[a-zA-Z0-9_-]*[Vv]ehicle-?(?:card|item|tile))\b/;

  function isCardElement(el) {
    const tag = tagOf(el);
    if (!tag) return false;
    if (tag === "article") return true;
    const cls = typeof el.className === "string" ? el.className : "";
    if (cls && CARD_CLASS_RE.test(cls)) return true;
    return false;
  }

  function getRole(el) {
    const tag = tagOf(el);
    if (tag === "iframe") return "iframe";
    const explicit = el && el.getAttribute ? el.getAttribute("role") : "";
    if (typeof explicit === "string" && explicit) return explicit.toLowerCase();
    if (isContentEditableEl(el)) return "textbox";
    if (tag === "a") return "link";
    if (tag === "button" || tag === "summary") return "button";
    if (tag === "select") return "select";
    if (tag === "textarea") return "textbox";
    if (tag === "canvas") return "canvas";
    if (tag === "input") {
      const type = String((el.getAttribute && el.getAttribute("type")) || "text").toLowerCase();
      if (type === "submit" || type === "button" || type === "reset") return "button";
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      return "input:" + type;
    }
    if (/^h[1-6]$/.test(tag)) return "heading";
    if (isCardElement(el)) return "card";
    if (elToUid.has(el)) {
      const meta = uidToMeta.get(elToUid.get(el));
      if (meta && meta.role) return meta.role;
    }
    return tag;
  }

  function getLabel(el, maxLen = 80) {
    const aria = el.getAttribute("aria-label")
      || el.getAttribute("title")
      || el.getAttribute("placeholder")
      || el.getAttribute("data-placeholder")
      || el.getAttribute("aria-placeholder");
    if (aria) {
      const cleaned = cleanStr(aria, maxLen);
      if (isContentEditableEl(el)) elToStableLabel.set(el, cleaned);
      return cleaned;
    }
    if (el.id) {
      const lbl = document.querySelector(`label[for="${cssEscape(el.id)}"]`);
      if (lbl) return cleanStr(lbl.innerText || lbl.textContent, maxLen);
    }
    if (isContentEditableEl(el)) {
      const parent = el.parentElement;
      if (parent) {
        const ph = parent.querySelector(".public-DraftEditorPlaceholder-root, [data-placeholder], .placeholder");
        if (ph && ph !== el) {
          const phText = ph.getAttribute("data-placeholder") || ph.innerText || ph.textContent;
          if (phText) {
            const cleaned = cleanStr(phText, maxLen);
            elToStableLabel.set(el, cleaned);
            return cleaned;
          }
        }
        const ancestor = parent.closest && parent.closest("[aria-label], [data-placeholder], [aria-placeholder]");
        if (ancestor) {
          const ancLabel = ancestor.getAttribute("aria-label")
            || ancestor.getAttribute("data-placeholder")
            || ancestor.getAttribute("aria-placeholder");
          if (ancLabel) {
            const cleaned = cleanStr(ancLabel, maxLen);
            if (!elToStableLabel.has(el)) elToStableLabel.set(el, cleaned);
            return elToStableLabel.get(el) || cleaned;
          }
        }
      }
      if (elToStableLabel.has(el)) {
        return elToStableLabel.get(el);
      }
      const fallback = cleanStr(el.getAttribute("name") || el.getAttribute("data-testid") || el.id || "richtext", maxLen);
      elToStableLabel.set(el, fallback);
      return fallback;
    }
    const tag = tagOf(el);
    if (tag === "input" || tag === "textarea" || tag === "select" || tag === "canvas") {
      return cleanStr(el.name || el.id || tag, maxLen);
    }
    if (tag === "iframe") {
      return cleanStr(el.getAttribute("title") || el.id || el.getAttribute("name") || "iframe", maxLen);
    }
    return cleanStr(el.innerText || el.textContent || "", maxLen);
  }

  function isCrossOriginIframeEl(el) {
    if (!el || tagOf(el) !== "iframe") return false;
    try {
      return !(el.contentDocument && el.contentDocument.documentElement);
    } catch (_) {
      return true;
    }
  }

  function getCrossOriginIframeInfo(el) {
    if (tagOf(el) !== "iframe") return null;
    if (el.getAttribute("aria-hidden") === "true") return null;
    const style = window.getComputedStyle(el);
    if (style.pointerEvents === "none") return null;
    const rect = el.getBoundingClientRect();
    if (rect.width < 16 || rect.height < 16) return null;

    const rawSrc = String(el.getAttribute("src") || el.src || "").trim();
    let parsedOrigin = "";
    let parsedHost = "";
    if (rawSrc && rawSrc !== "about:blank" && !rawSrc.startsWith("javascript:")) {
      try {
        const u = new URL(rawSrc, location.href);
        parsedOrigin = u.origin || "";
        parsedHost = u.host || u.hostname || "";
      } catch (_) {}
    }
    let docAccessible = false;
    try {
      docAccessible = Boolean(el.contentDocument && el.contentDocument.documentElement);
    } catch (_) {
      docAccessible = false;
    }
    const hasCrossOriginUrl = Boolean(
      parsedOrigin && parsedOrigin !== "null" && parsedOrigin !== location.origin
    );
    const isIsolated = !docAccessible && Boolean(
      (rawSrc && rawSrc !== "about:blank") || el.hasAttribute("sandbox")
    );
    if (!hasCrossOriginUrl && !isIsolated) return null;

    const idAttr = cleanStr(el.id || "", 80);
    const nameAttr = cleanStr(el.getAttribute("name") || "", 80);
    const titleAttr = cleanStr(el.getAttribute("title") || el.getAttribute("aria-label") || "", 80);
    let assocLabel = "";
    if (el.id) {
      const lbl = document.querySelector(`label[for="${cssEscape(el.id)}"]`);
      if (lbl) assocLabel = cleanStr(lbl.innerText || lbl.textContent, 80);
    }
    if (!assocLabel && el.parentElement && el.parentElement.id) {
      const pLbl = document.querySelector(`label[for="${cssEscape(el.parentElement.id)}"]`);
      if (pLbl) assocLabel = cleanStr(pLbl.innerText || pLbl.textContent, 80);
    }
    if (!assocLabel && el.closest) {
      const wrapLbl = el.closest("label");
      if (wrapLbl) assocLabel = cleanStr(wrapLbl.innerText || wrapLbl.textContent, 80);
    }
    const originStr = (parsedOrigin && parsedOrigin !== "null")
      ? parsedOrigin
      : (parsedHost || (rawSrc.startsWith("data:") ? "data:" : "cross-origin"));
    const label = titleAttr || assocLabel || idAttr || nameAttr || parsedHost || "hosted-field";
    const ix = Math.round(rect.left);
    const iy = Math.round(rect.top);
    const iw = Math.round(rect.width);
    const ih = Math.round(rect.height);

    let body = `iframe "${label}"`;
    if (idAttr) body += ` id="${idAttr}"`;
    if (nameAttr && nameAttr !== idAttr) body += ` name="${nameAttr}"`;
    else if (nameAttr && !idAttr) body += ` name="${nameAttr}"`;
    else if (nameAttr) body += ` name="${nameAttr}"`;
    if (titleAttr) body += ` title="${titleAttr}"`;
    body += ` origin="${originStr}" (${ix},${iy}) [${iw}x${ih}] [visible, cross-origin]`;
    const searchBlob = `${label} ${idAttr} ${nameAttr} ${titleAttr} ${originStr} iframe`.toLowerCase();
    return { label, body, searchBlob, x: ix, y: iy, w: iw, h: ih, origin: originStr };
  }

  const NON_POINTER_SCAN_TAGS = new Set([
    "html", "body", "head", "script", "style", "link", "meta", "noscript", "template",
    "svg", "path", "g", "circle", "rect", "polygon", "line", "polyline", "defs", "use", "symbol",
    "img", "picture", "source", "video", "audio", "br", "hr",
    "button", "a", "input", "select", "textarea", "label", "option", "optgroup",
    "canvas", "iframe", "table", "thead", "tbody", "tfoot", "tr", "th",
    "ul", "ol", "dl", "nav", "header", "footer", "main", "form", "fieldset",
    "h1", "h2", "h3", "h4", "h5", "h6", "p"
  ]);

  const SEMANTIC_INTERACTIVE_ANCESTOR_SEL = "button, a[href], label, select, textarea, input, summary, [role='button'], [role='link'], [role='tab'], [role='menuitem'], [role='checkbox'], [role='switch'], [role='option'], [role='textbox'], [role='searchbox'], [role='combobox'], [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only']";

  function hasDirectClickBinding(el) {
    if (!el) return false;
    if (typeof el.onclick === "function" || (el.hasAttribute && el.hasAttribute("onclick"))) {
      return true;
    }
    if (el.hasAttribute) {
      if (
        el.hasAttribute("@click")
        || el.hasAttribute("x-on:click")
        || el.hasAttribute("(click)")
        || el.hasAttribute("ng-click")
      ) {
        return true;
      }
    }
    try {
      const ownKeys = Object.getOwnPropertyNames(el);
      for (let i = 0; i < ownKeys.length; i++) {
        const k = ownKeys[i];
        if (k.startsWith("__reactProps$") || k.startsWith("__reactEventHandlers$")) {
          const props = el[k];
          if (
            props
            && (
              typeof props.onClick === "function"
              || typeof props.onClickCapture === "function"
              || typeof props.onMouseUp === "function"
              || typeof props.onPointerUp === "function"
            )
          ) {
            return true;
          }
        } else if (k === "__vei" && el.__vei && (el.__vei.onClick || el.__vei.onclick)) {
          return true;
        }
      }
    } catch (_) {}
    return false;
  }

  function collectInteractivePointerElements(semanticSet, maxPointerItems = 60) {
    const root = document.body || document.documentElement;
    if (!root) return [];
    const all = queryAllDeep("*", root);
    const maxScan = Math.min(all.length, 4000);
    const vw = window.innerWidth || 1280;
    const vh = window.innerHeight || 800;
    const results = [];
    const acceptedTextByEl = new Map();

    for (let i = 0; i < maxScan && results.length < maxPointerItems; i++) {
      const el = all[i];
      if (!el || semanticSet.has(el)) continue;
      const tag = tagOf(el);
      if (!tag || NON_POINTER_SCAN_TAGS.has(tag)) continue;
      if (el.getAttribute && (el.getAttribute("aria-hidden") === "true" || el.hasAttribute("disabled"))) continue;
      if (el.getAttribute && el.getAttribute("role")) continue;
      if (el.closest && el.closest(SEMANTIC_INTERACTIVE_ANCESTOR_SEL)) continue;

      const directClick = hasDirectClickBinding(el);
      const tabIdxZero = el.getAttribute && el.getAttribute("tabindex") === "0";
      let style = null;
      if (!directClick) {
        style = window.getComputedStyle(el);
        if (style.cursor !== "pointer") continue;
        if (!tabIdxZero && !isCardElement(el) && el.parentElement) {
          const pStyle = window.getComputedStyle(el.parentElement);
          if (pStyle.cursor === "pointer") continue;
        }
      } else {
        style = window.getComputedStyle(el);
      }
      if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0" || style.pointerEvents === "none") {
        continue;
      }
      const rect = el.getBoundingClientRect();
      if (rect.width < 24 || rect.height < 18) continue;
      if (rect.width > vw * 0.96 && rect.height > vh * 0.85) continue;

      if (el.querySelectorAll) {
        const subCards = el.querySelectorAll(".MuiCard-root, article");
        if (subCards && subCards.length > 2) continue;
      }

      const rawText = String(
        el.getAttribute("aria-label")
        || el.getAttribute("title")
        || el.innerText
        || el.textContent
        || ""
      ).replace(/\s+/g, " ").trim();
      if (rawText.length < 2 || rawText.length > 900) continue;

      // Skip if an already-accepted interactive ancestor has identical normalized text
      let dupAncestor = false;
      let anc = el.parentElement;
      while (anc && anc !== root) {
        if (acceptedTextByEl.has(anc) && acceptedTextByEl.get(anc) === rawText) {
          dupAncestor = true;
          break;
        }
        anc = anc.parentElement;
      }
      if (dupAncestor) continue;

      // Skip if this is merely a styling wrapper around a single semantic link/button with identical text
      let wrapsIdenticalSemantic = false;
      if (el.querySelectorAll) {
        const semKids = el.querySelectorAll("a[href], button, input, select, textarea, [role='button'], [role='link']");
        if (semKids.length === 1 && semanticSet.has(semKids[0])) {
          const kidText = String(semKids[0].innerText || semKids[0].textContent || semKids[0].getAttribute("aria-label") || "").replace(/\s+/g, " ").trim();
          if (kidText === rawText) wrapsIdenticalSemantic = true;
        }
      }
      if (wrapsIdenticalSemantic) continue;

      acceptedTextByEl.set(el, rawText);
      results.push(el);
    }
    return results;
  }

  function classifyInteractiveElementRole(el) {
    if (isCardElement(el)) return "card";
    const rect = el.getBoundingClientRect();
    const txtLen = String(el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().length;
    if (rect.width >= 140 && rect.height >= 72 && txtLen >= 20) return "card";
    return "button";
  }

  function getValue(el) {
    if (store.autofilled?.has(el)) return "[redacted]";
    if (isContentEditableEl(el)) {
      return cleanStr(el.innerText || el.textContent || "", 80);
    }
    const tag = tagOf(el);
    if (tag === "input") {
      const type = String((el.getAttribute && el.getAttribute("type")) || "text").toLowerCase();
      if (type === "checkbox" || type === "radio") return el.checked ? "checked" : "unchecked";
      return cleanStr(el.value || "", 60);
    }
    if (tag === "textarea" || tag === "select") {
      return cleanStr(el.value || "", 60);
    }
    if (el.getAttribute("aria-checked")) {
      return el.getAttribute("aria-checked") === "true" ? "checked" : "unchecked";
    }
    return "";
  }

  function getPageFooterScope(el, footerLinkCache) {
    if (!el || !el.closest) return null;
    const footerEl = el.closest("footer, [role='contentinfo']");
    if (!footerEl) return null;
    if (footerEl.closest("dialog, [role='dialog'], [aria-modal='true'], form, main, [role='main']")) {
      return null;
    }
    let linkCount = footerLinkCache.get(footerEl);
    if (linkCount === undefined) {
      linkCount = footerEl.querySelectorAll ? footerEl.querySelectorAll("a[href]").length : 0;
      footerLinkCache.set(footerEl, linkCount);
    }
    return linkCount >= 8 ? footerEl : null;
  }

  function getPageNavScope(el, navLinkCache) {
    if (!el || !el.closest) return null;
    const navSel = "nav, aside, [role='navigation'], [role='complementary'], #d-sidebar, .sidebar-wrapper, .sidebar-container";
    const skipAncSel = "dialog, [role='dialog'], [aria-modal='true'], form, [role='tablist'], article";
    let navEl = el.closest(navSel);
    if (!navEl) return null;
    while (navEl.parentElement && navEl.parentElement.closest) {
      const outer = navEl.parentElement.closest(navSel);
      if (!outer || outer.closest(skipAncSel)) break;
      navEl = outer;
    }
    if (navEl.closest(skipAncSel)) {
      return null;
    }
    let itemCount = navLinkCache.get(navEl);
    if (itemCount === undefined) {
      itemCount = navEl.querySelectorAll
        ? navEl.querySelectorAll("a[href], button, [role='link'], [role='menuitem']").length
        : 0;
      navLinkCache.set(navEl, itemCount);
    }
    return itemCount >= 12 ? navEl : null;
  }

  function collectPrimaryStaticEntries(capturedSet, capturedLabels, footerLinkCache, foldFooter, maxStaticItems = 28) {
    const entries = [];
    if (maxStaticItems <= 0 || !document.body) return entries;
    const seenLabels = new Set();
    for (const lbl of capturedLabels) {
      if (lbl) seenLabels.add(lbl.toLowerCase());
    }
    const isCoveredByCaptured = (el, normTxt) => {
      if (!normTxt || normTxt.length < 2) return true;
      const lower = normTxt.toLowerCase();
      if (seenLabels.has(lower)) return true;
      let cur = el;
      while (cur && cur !== document.body) {
        if (capturedSet.has(cur)) return true;
        cur = cur.parentElement;
      }
      return false;
    };

    // 1. Static or partially-uncovered data table rows (`<tr>`)
    const allRows = document.querySelectorAll("tbody tr, table tr");
    for (let i = 0; i < allRows.length && entries.length < maxStaticItems; i++) {
      const tr = allRows[i];
      if (!isVisible(tr)) continue;
      if (foldFooter && getPageFooterScope(tr, footerLinkCache)) continue;
      if (tr.closest("nav, [role='navigation']")) continue;
      const cells = tr.cells ? Array.from(tr.cells) : Array.from(tr.querySelectorAll("td"));
      if (cells.length === 0) continue;
      let hasTd = false;
      const uncoveredParts = [];
      let rowHasInteractive = false;
      for (const cell of cells) {
        if (tagOf(cell) === "td") hasTd = true;
        const cellHasInteractive = Array.from(cell.querySelectorAll("*")).some(ch => capturedSet.has(ch)) || capturedSet.has(cell);
        if (cellHasInteractive) {
          rowHasInteractive = true;
          continue;
        }
        const ct = cleanStr(cell.innerText || cell.textContent || "", 56);
        if (ct) uncoveredParts.push(ct);
      }
      if (!hasTd || uncoveredParts.length === 0) continue;
      const rowSummary = cleanStr(uncoveredParts.join(" | "), 140);
      if (!rowSummary || rowSummary.length < 2) continue;
      if (rowHasInteractive) {
        // Skip if every uncovered cell is already a substring of an interactive label in this row
        const rowInteractiveText = Array.from(tr.querySelectorAll("*"))
          .filter(ch => capturedSet.has(ch))
          .map(ch => cleanStr(ch.innerText || ch.textContent || "", 120).toLowerCase())
          .join(" ");
        const allRedundant = uncoveredParts.every(p => rowInteractiveText.includes(p.toLowerCase()));
        if (allRedundant) continue;
      }
      const lowerRow = rowSummary.toLowerCase();
      if (seenLabels.has(lowerRow)) continue;
      seenLabels.add(lowerRow);
      entries.push({ el: tr, role: "row", label: rowSummary });
    }

    // 2. Concise leaf text blocks inside <main> / [role="main"] / article / open dialogs (or compact body)
    let roots = Array.from(document.querySelectorAll("dialog[open], [role='dialog'], [aria-modal='true'], main, [role='main'], article"))
      .filter(r => isVisible(r));
    const usingBodyFallback = roots.length === 0;
    if (usingBodyFallback) {
      roots = [document.body];
    }
    const INLINE_TAGS = new Set(["span", "strong", "b", "em", "i", "code", "small", "time", "mark", "abbr", "sup", "sub", "br", "wbr"]);
    const BLOCK_SKIP_SEL = "script, style, noscript, svg, template, table, nav, [role='navigation'], footer, [role='contentinfo'], [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only']";
    const textSel = "p, li, dt, dd, h4, h5, h6, [data-testid], [class*='price'], [class*='total'], [class*='confirm'], [class*='amount'], [class*='summary'], [class*='error'], [class*='msg'], [class*='trip'], div, span";

    for (const root of roots) {
      if (entries.length >= maxStaticItems) break;
      const cands = root.querySelectorAll(textSel);
      for (let i = 0; i < cands.length && entries.length < maxStaticItems; i++) {
        const el = cands[i];
        if (capturedSet.has(el)) continue;
        if (el.closest(BLOCK_SKIP_SEL)) continue;
        if (usingBodyFallback && el.closest("header, [role='banner'], aside")) continue;
        const tag = tagOf(el);
        if (tag === "label" || el.closest("label")) continue;
        if (el.querySelector("button, a[href], input, select, textarea, div, p, ul, ol, dl, table, section, article, form, h1, h2, h3, h4")) {
          continue;
        }
        const childEls = el.children;
        if (childEls.length > 4) continue;
        let onlyInlineChildren = true;
        for (let c = 0; c < childEls.length; c++) {
          if (!INLINE_TAGS.has(tagOf(childEls[c]))) {
            onlyInlineChildren = false;
            break;
          }
        }
        if (!onlyInlineChildren) continue;
        // If parent is also an inline-only leaf with identical text, let parent emit once and skip child
        const par = el.parentElement;
        if (par && par !== root && par !== document.body && !par.querySelector("button, a[href], input, select, textarea, div, p, ul, ol, table")) {
          const parTxt = cleanStr(par.innerText || par.textContent || "", 140);
          const ownTxt0 = cleanStr(el.innerText || el.textContent || "", 140);
          if (parTxt && parTxt === ownTxt0 && (tag === "span" || INLINE_TAGS.has(tag))) {
            continue;
          }
        }
        if (!isVisible(el)) continue;
        const txt = cleanStr(el.innerText || el.textContent || "", 140);
        if (!txt || txt.length < 3) continue;
        if (isCoveredByCaptured(el, txt)) continue;
        seenLabels.add(txt.toLowerCase());
        capturedSet.add(el);
        entries.push({ el, role: "text", label: txt });
      }
    }
    return entries;
  }

  function collectCanvasImages() {
    const out = [];
    const nodes = Array.from(queryAllDeep("canvas"));
    for (const el of nodes) {
      if (!isVisible(el)) continue;
      const uid = getUid(el);
      const label = getLabel(el, 80);
      const rect = el.getBoundingClientRect();
      const cx = Math.round(rect.left);
      const cy = Math.round(rect.top);
      const cw = Math.round(rect.width);
      const ch = Math.round(rect.height);
      if (cw < 40 || ch < 24) continue;
      let dataUrl = "";
      try { dataUrl = el.toDataURL("image/png"); } catch (_) {}
      if (dataUrl) out.push({ uid, label, x: cx, y: cy, w: cw, h: ch, dataUrl });
    }
    return out;
  }

  function collectSnapshot(query = "", maxItems = 180, foldTables = true, fullPage = false, expectedViewportWidth = null) {
    const q = String(query || "").toLowerCase();
    const effectiveMaxItems = (!foldTables || fullPage) ? Math.max(maxItems, 320) : maxItems;
    const foldFooter = Boolean(foldTables && !fullPage && !q);
    const footerLinkCache = new Map();
    const navLinkCache = new Map();
    const navPreCount = new Map();
    const maxVisibleNavItems = 8;
    const sel = "button, a[href], input, select, textarea, canvas, iframe, summary, [role='button'], [role='link'], [role='tab'], [role='menuitem'], [role='checkbox'], [role='switch'], [role='option'], [role='textbox'], [role='searchbox'], [role='combobox'], [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only'], h1, h2, h3, [data-status], [role='status'], [role='alert'], output, .result, #result, #status";
    const semNodes = Array.from(queryAllDeep(sel)).filter(el => !isOverlay(el));
    const semanticSet = new Set(semNodes);
    const pointerExtras = collectInteractivePointerElements(semanticSet, 60);
    const pointerSet = new Set(pointerExtras);
    let nodes = semNodes;
    if (pointerExtras.length > 0) {
      nodes = semNodes.concat(pointerExtras);
    }

    const capturedSet = new Set();
    const capturedLabels = [];
    const stagedItems = [];
    const canvases = [];
    let primaryBudgetUsed = 0;

    for (const el of nodes) {
      if (primaryBudgetUsed >= effectiveMaxItems || stagedItems.length >= effectiveMaxItems + 220) break;
      if (!isVisible(el)) continue;
      if (
        el.parentElement
        && el.parentElement.closest("[contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only']")
      ) {
        const tag = tagOf(el);
        if (tag !== "button" && tag !== "a" && tag !== "input" && tag !== "select") {
          continue;
        }
      }
      const isPointerExtra = pointerSet.has(el);
      const role = isPointerExtra ? classifyInteractiveElementRole(el) : getRole(el);
      if (role === "iframe") {
        const info = getCrossOriginIframeInfo(el);
        if (!info) continue;
        if (q && !info.searchBlob.includes(q)) continue;
        const uid = getUid(el);
        uidToMeta.set(uid, { role: "iframe", label: info.label });
        capturedSet.add(el);
        if (info.label) capturedLabels.push(info.label);
        const fullLine = `${uid} ${info.body}`;
        stagedItems.push({ el, uid, role: "iframe", label: info.label, val: "", body: info.body, fullLine });
        primaryBudgetUsed += 1;
        continue;
      }
      const label = getLabel(el, role === "card" ? 140 : 80);
      const val = getValue(el);
      if (role === "canvas") {
        const uid = getUid(el);
        uidToMeta.set(uid, { role: "canvas", label });
        capturedSet.add(el);
        const rect = el.getBoundingClientRect();
        const cx = Math.round(rect.left);
        const cy = Math.round(rect.top);
        const cw = Math.round(rect.width);
        const ch = Math.round(rect.height);
        canvases.push({ uid, label, x: cx, y: cy, w: cw, h: ch });
        const body = `canvas "${label}" (${cx},${cy}) [${cw}x${ch}]`;
        const fullLine = `${uid} ${body}`;
        if (!q || label.toLowerCase().includes(q) || "canvas".includes(q)) {
          stagedItems.push({ el, uid, role: "canvas", label, val: "", body, fullLine });
          primaryBudgetUsed += 1;
        }
        continue;
      }
      if (!label && !val && !role.startsWith("input") && role !== "textbox" && role !== "select") continue;
      capturedSet.add(el);
      if (label) capturedLabels.push(label);
      if (val) capturedLabels.push(val);
      if (q && !label.toLowerCase().includes(q) && !val.toLowerCase().includes(q) && !role.includes(q)) continue;

      const uid = getUid(el);
      uidToMeta.set(uid, { role, label });
      let body = role;
      if (label) body += ` "${label}"`;
      if (val && val !== label) body += ` val="${val}"`;
      // [4.6] One-shot expansion for high-failure compound controls (select, date/time, file)
      const compoundTag = tagOf(el);
      if (compoundTag === "select") {
        const opts = Array.from(el.options || []);
        const totalOpts = opts.length;
        const preview = opts.slice(0, 16).map(o => {
          const ol = String(o.textContent || "").trim().replace(/\s+/g, " ").slice(0, 32);
          const ov = String(o.value || "");
          const mark = o.selected ? "*" : "";
          const dis = o.disabled ? "!" : "";
          return ol && ol !== ov ? `${ol}(${ov})${mark}${dis}` : `${ov || ol}${mark}${dis}`;
        });
        body += ` opts=[${preview.join(", ")}] (total=${totalOpts})`;
      } else if (compoundTag === "input") {
        const itype = String(el.type || "text").toLowerCase();
        const dtFormats = {
          date: "YYYY-MM-DD",
          time: "HH:MM",
          "datetime-local": "YYYY-MM-DDTHH:MM",
          month: "YYYY-MM",
          week: "YYYY-Www"
        };
        if (dtFormats[itype]) {
          body += ` fmt=${dtFormats[itype]}`;
          if (el.min) body += ` min="${el.min}"`;
          if (el.max) body += ` max="${el.max}"`;
          if (el.step) body += ` step="${el.step}"`;
        } else if (itype === "file") {
          if (el.accept) body += ` accept="${String(el.accept).slice(0, 80)}"`;
          if (el.multiple) body += " multiple";
          const fnames = el.files ? Array.from(el.files).map(f => f.name).filter(Boolean) : [];
          if (fnames.length) body += ` files=${JSON.stringify(fnames.slice(0, 5))}`;
        }
      }
      if (el.disabled) body += " [disabled]";
      const fullLine = `${uid} ${body}`;
      stagedItems.push({ el, uid, role, label, val, body, fullLine });
      let willFold = false;
      if (foldFooter && !role.startsWith("input") && role !== "textbox" && role !== "select") {
        if (getPageFooterScope(el, footerLinkCache)) {
          willFold = true;
        } else {
          const nScope = getPageNavScope(el, navLinkCache);
          if (nScope) {
            const seenN = (navPreCount.get(nScope) || 0) + 1;
            navPreCount.set(nScope, seenN);
            if (seenN > maxVisibleNavItems) willFold = true;
          }
        }
      }
      if (!willFold) primaryBudgetUsed += 1;
    }

    // Collect concise primary static text & uncovered data-table rows within remaining budget
    const remainingBudget = Math.min(28, Math.max(0, effectiveMaxItems - primaryBudgetUsed));
    if (remainingBudget > 0) {
      const staticEntries = collectPrimaryStaticEntries(capturedSet, capturedLabels, footerLinkCache, foldFooter, remainingBudget);
      for (const se of staticEntries) {
        if (q && !se.label.toLowerCase().includes(q) && !se.role.includes(q)) continue;
        const uid = getUid(se.el);
        uidToMeta.set(uid, { role: se.role, label: se.label });
        const body = `${se.role} "${se.label}"`;
        const fullLine = `${uid} ${body}`;
        stagedItems.push({ el: se.el, uid, role: se.role, label: se.label, val: "", body, fullLine });
      }
    }

    if (stagedItems.length > 1) {
      stagedItems.sort((a, b) => {
        if (a.el === b.el) return 0;
        const pos = a.el.compareDocumentPosition(b.el);
        if (pos & Node.DOCUMENT_POSITION_FOLLOWING) return -1;
        if (pos & Node.DOCUMENT_POSITION_PRECEDING) return 1;
        return 0;
      });
      // [4.7] Colliding-control disambiguation: append unique row/card context window when >=2 controls share (role, label)
      const dupGroups = new Map();
      for (const item of stagedItems) {
        if (!item.label) continue;
        const key = `${item.role}\x00${item.label.toLowerCase()}`;
        let grp = dupGroups.get(key);
        if (!grp) { grp = []; dupGroups.set(key, grp); }
        grp.push(item);
      }
      for (const grp of dupGroups.values()) {
        if (grp.length < 2) continue;
        const rowHints = grp.map(item => {
          const row = item.el.closest ? item.el.closest("tr, li, [role='row'], [role='listitem'], article, section, .card") : null;
          const rawText = row ? String(row.innerText || row.textContent || "").replace(/\s+/g, " ").trim() : "";
          const stripped = rawText.replace(item.label, "").replace(/\s+/g, " ").trim().slice(0, 48);
          const iconAttr = item.el.getAttribute && (item.el.getAttribute("data-icon") || item.el.getAttribute("aria-keyshortcuts") || "");
          return { stripped, iconAttr };
        });
        const seenHints = new Map();
        for (let i = 0; i < grp.length; i++) {
          const item = grp[i];
          const h = rowHints[i];
          let hint = "";
          if (h.stripped) {
            const count = (seenHints.get(h.stripped) || 0) + 1;
            seenHints.set(h.stripped, count);
            hint = count > 1 ? `in:"${h.stripped}" #${count}` : `in:"${h.stripped}"`;
          } else if (h.iconAttr) {
            hint = `key:"${h.iconAttr}"`;
          } else {
            hint = `#${i + 1}`;
          }
          item.body += ` ${hint}`;
          item.fullLine = `${item.uid} ${item.body}`;
        }
      }
    }

    const currentMap = new Map();
    const lines = [];
    const tbodyRows = new Map();
    const foldedStats = new Map();
    const footerStats = new Map();
    const navSeenCounts = new Map();
    const navStats = new Map();
    const maxVisibleTableRows = 6;

    for (const item of stagedItems) {
      const el = item.el;
      let isFolded = false;
      if (foldFooter && !item.role.startsWith("input") && item.role !== "textbox" && item.role !== "select") {
        const footerScope = getPageFooterScope(el, footerLinkCache);
        if (footerScope) {
          let fst = footerStats.get(footerScope);
          if (!fst) {
            fst = { count: 0, firstUid: item.uid, lastUid: item.uid };
            footerStats.set(footerScope, fst);
          }
          fst.count += 1;
          fst.lastUid = item.uid;
          isFolded = true;
        } else {
          const navScope = getPageNavScope(el, navLinkCache);
          if (navScope) {
            const seenNav = (navSeenCounts.get(navScope) || 0) + 1;
            navSeenCounts.set(navScope, seenNav);
            if (seenNav > maxVisibleNavItems) {
              let nst = navStats.get(navScope);
              if (!nst) {
                nst = { count: 0, firstUid: item.uid, lastUid: item.uid };
                navStats.set(navScope, nst);
              }
              nst.count += 1;
              nst.lastUid = item.uid;
              isFolded = true;
            }
          }
        }
      }
      if (!isFolded && foldTables && !q) {
        const tr = tagOf(el) === "tr" ? el : (el.closest ? el.closest("tbody tr") : null);
        const tbody = tr ? tr.parentElement : null;
        if (tbody && tagOf(tbody) === "tbody" && tr) {
          let rowSet = tbodyRows.get(tbody);
          if (!rowSet) {
            rowSet = new Set();
            tbodyRows.set(tbody, rowSet);
          }
          rowSet.add(tr);
          if (rowSet.size > maxVisibleTableRows) {
            let st = foldedStats.get(tbody);
            if (!st) {
              st = { rows: new Set(), count: 0, firstUid: item.uid, lastUid: item.uid };
              foldedStats.set(tbody, st);
            }
            st.rows.add(tr);
            st.count += 1;
            st.lastUid = item.uid;
            isFolded = true;
          }
        }
      }
      currentMap.set(item.uid, {
        uid: item.uid,
        role: item.role,
        label: item.label,
        val: item.val,
        body: item.body,
        fullLine: item.fullLine,
        folded: isFolded
      });
      if (!isFolded) {
        lines.push(item.fullLine);
      }
    }

    for (const [oUid, oItem] of ocrTargets.entries()) {
      if (q && !oItem.label.toLowerCase().includes(q) && !oUid.toLowerCase().includes(q) && !"canvas-text".includes(q)) {
        continue;
      }
      const body = `canvas-text "${oItem.label}" (${oItem.x},${oItem.y})`;
      const fullLine = `${oUid} ${body}`;
      currentMap.set(oUid, { uid: oUid, role: "canvas-text", label: oItem.label, val: "", body, fullLine, folded: false });
      lines.push(fullLine);
    }

    for (const st of foldedStats.values()) {
      lines.push(`# ... +${st.rows.size} rows (${st.firstUid}..${st.lastUid}, ${st.count} items indexed; target by label/UID)`);
    }
    for (const nst of navStats.values()) {
      lines.push(`# nav: +${nst.count} items folded (${nst.firstUid}..${nst.lastUid} indexed; pass fullPage=true or query=... to expand)`);
    }
    for (const fst of footerStats.values()) {
      lines.push(`# footer: +${fst.count} items folded (${fst.firstUid}..${fst.lastUid} indexed; pass fullPage=true or query=... to expand)`);
    }

    const allFullLines = [];
    for (const item of currentMap.values()) {
      allFullLines.push(item.fullLine);
    }
    const newCrc = crc32(allFullLines.join("\n"));
    const layoutIssues = query ? [] : collectLayoutIssues(stagedItems, expectedViewportWidth);
    return { currentMap, lines, canvases, newCrc, totalCount: currentMap.size, layoutIssues };
  }

  const UNIVERSAL_ICON_RE = /\b(logo|search|find|close|dismiss|cancel|menu|nav|navigation|hamburger|refresh|reload|sync|back|forward|previous|prev|next|more|options|settings|clear|reset|copy|share|star|favorite|pin|unpin|bookmark|play|pause|stop|mute|unmute|volume|expand|collapse|fullscreen|zoom|theme|dark|light|avatar|profile|account|notifications?|help|info|filter|sort|delete|remove|trash|edit|plus|minus)\b/i;

  function collectLayoutIssues(stagedItems, expectedViewportWidth = null) {
    const issues = [];
    const root = document.scrollingElement || document.documentElement;
    const layoutViewport = document.compatMode === "BackCompat"
      ? (document.body || document.documentElement)
      : document.documentElement;
    const vw = (layoutViewport && layoutViewport.clientWidth) || window.innerWidth || 1280;
    const vh = (layoutViewport && layoutViewport.clientHeight) || window.innerHeight || 800;
    const rawExpectedW = Number(
      expectedViewportWidth !== null && expectedViewportWidth !== undefined
        ? expectedViewportWidth
        : (window.__fmuExpectedViewport && window.__fmuExpectedViewport.width)
    );
    const hasExpectedW = Number.isFinite(rawExpectedW) && rawExpectedW > 0;
    const effectiveVw = hasExpectedW ? Math.min(vw, rawExpectedW) : vw;
    let modalRoot = null;
    const modals = document.querySelectorAll("[aria-modal='true'], dialog[open]");
    for (let i = modals.length - 1; i >= 0; i--) {
      if (isVisible(modals[i])) {
        modalRoot = modals[i];
        break;
      }
    }

    if (!modalRoot && root) {
      const rootOx = document.documentElement ? window.getComputedStyle(document.documentElement).overflowX : "visible";
      const bodyOx = document.body ? window.getComputedStyle(document.body).overflowX : "visible";
      const scrollW = Math.max(
        Number(root.scrollWidth || 0),
        Number((document.documentElement && document.documentElement.scrollWidth) || 0)
      );
      const scrollOverflow = (rootOx !== "hidden" && rootOx !== "clip" && bodyOx !== "hidden" && bodyOx !== "clip")
        ? Math.round(scrollW - vw)
        : 0;
      const viewportStretch = (window === window.top && hasExpectedW && vw > rawExpectedW + 2)
        ? Math.round(Math.max(vw, scrollW) - rawExpectedW)
        : 0;
      if (viewportStretch > 2) {
        issues.push(`doc_overflow(+${viewportStretch}px viewport=${vw}px scroll=${scrollW}px at ${Math.round(rawExpectedW)}x${vh})`);
      } else if (scrollOverflow > 2) {
        issues.push(`doc_overflow(+${scrollOverflow}px at ${Math.round(hasExpectedW ? rawExpectedW : vw)}x${vh})`);
      }
    }

    const styleCache = new Map();
    const getStyle = (node) => {
      let s = styleCache.get(node);
      if (!s) {
        s = window.getComputedStyle(node);
        styleCache.set(node, s);
      }
      return s;
    };

    const controls = [];
    for (const item of stagedItems) {
      const el = item.el;
      if (!el || !el.getBoundingClientRect) continue;
      if (isInClosedDetails(el)) continue;
      const rRole = item.role || "";
      const isAtomic = (
        rRole === "button"
        || rRole === "link"
        || rRole === "tab"
        || rRole === "checkbox"
        || rRole === "radio"
        || rRole === "switch"
        || rRole === "select"
        || rRole === "combobox"
        || rRole === "textbox"
        || rRole.startsWith("input")
      );
      if (!isAtomic) continue;
      if (modalRoot && !modalRoot.contains(el)) continue;

      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2 || r.right <= 0 || r.left >= vw) continue;

      let fixedRoot = null;
      let scrollRoot = null;
      let cur = el;
      while (cur && cur !== document.documentElement) {
        const cs = getStyle(cur);
        if (!fixedRoot && (cs.position === "fixed" || cs.position === "sticky")) {
          fixedRoot = cur;
        }
        if (
          !scrollRoot
          && cur !== document.body
          && (cs.overflowX === "auto" || cs.overflowX === "scroll" || cs.overflowY === "auto" || cs.overflowY === "scroll")
        ) {
          scrollRoot = cur;
        }
        cur = cur.parentElement;
      }

      if (effectiveVw < 768) {
        const tag = tagOf(el);
        const inpType = (el.getAttribute && el.getAttribute("type")) || "text";
        if (
          tag === "textarea"
          || tag === "select"
          || (tag === "input" && !/^(checkbox|radio|button|submit|reset|range|color|file|hidden|image)$/i.test(inpType))
        ) {
          const fs = parseFloat(getStyle(el).fontSize || "16");
          if (fs > 0 && fs < 15.5) {
            issues.push(`ios_input_zoom(${item.uid} "${cleanStr(item.label || tag, 22)}" ${Math.round(fs)}px<16px)`);
          }
        }
      }

      if (effectiveVw < 1024 && (rRole === "button" || rRole === "tab")) {
        const visTxt = String(el.innerText || "").replace(/\s+/g, " ").trim();
        const hasRasterImg = Boolean(el.querySelector && el.querySelector("img[src]"));
        if (!hasRasterImg && visTxt.length === 0 && item.label && item.label.length >= 4 && !UNIVERSAL_ICON_RE.test(item.label)) {
          issues.push(`unlabeled_touch_cta(${item.uid} "${cleanStr(item.label, 28)}")`);
        }
      }

      controls.push({ el, uid: item.uid, label: item.label || rRole, r, fixedRoot, scrollRoot });
    }

    for (let i = 0; i < controls.length && issues.length < 20; i++) {
      const a = controls[i];
      for (let j = i + 1; j < controls.length && issues.length < 20; j++) {
        const b = controls[j];
        if (a.fixedRoot !== b.fixedRoot || a.scrollRoot !== b.scrollRoot) continue;
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        const ix = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
        const iy = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
        if (ix > 3 && iy > 3) {
          issues.push(`overlap(${a.uid} "${cleanStr(a.label, 20)}" <-> ${b.uid} "${cleanStr(b.label, 20)}", ${Math.round(ix)}x${Math.round(iy)}px)`);
        }
      }
    }
    return issues;
  }

  function computeDiff(prevMap, curMap) {
    const delta = [];
    let foldedAdded = null;
    for (const [uid, oldItem] of prevMap.entries()) {
      if (!curMap.has(uid)) {
        if (!oldItem.folded) {
          delta.push(`- ${oldItem.fullLine}`);
        }
      }
    }
    for (const [uid, curItem] of curMap.entries()) {
      const oldItem = prevMap.get(uid);
      if (!oldItem) {
        if (curItem.folded) {
          if (!foldedAdded) {
            foldedAdded = { count: 0, firstUid: uid, lastUid: uid };
          }
          foldedAdded.count += 1;
          foldedAdded.lastUid = uid;
        } else {
          delta.push(`+ ${curItem.fullLine}`);
        }
      } else if (oldItem.body !== curItem.body) {
        if (oldItem.val !== curItem.val) {
          delta.push(`~ ${uid} ${curItem.role} "${curItem.label}" val="${oldItem.val}" -> val="${curItem.val}"`);
        } else if (oldItem.label !== curItem.label) {
          delta.push(`~ ${uid} ${curItem.role} "${oldItem.label}" -> "${curItem.label}"`);
        } else {
          delta.push(`~ ${curItem.fullLine}`);
        }
      }
    }
    if (foldedAdded) {
      delta.push(`# ... +${foldedAdded.count} folded items (${foldedAdded.firstUid}..${foldedAdded.lastUid} indexed; target by label/UID)`);
    }
    return delta;
  }

  function editableTarget(el) {
    let target = el;
    if (tagOf(target) === "label" && target.control) {
      target = target.control;
    }
    const tag0 = tagOf(target);
    if (tag0 !== "input" && tag0 !== "textarea" && tag0 !== "select" && !isContentEditableEl(target)) {
      const inner = queryOneDeep(
        "[contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only'], textarea, input:not([type='hidden']):not([type='submit']):not([type='button']):not([type='reset']):not([type='checkbox']):not([type='radio']):not([type='file']), select",
        target
      );
      if (inner) target = inner;
    }
    return target;
  }

  function visibleTextOf(rootEl, skipControls = false, skipLive = false) {
    if (!rootEl) return "";
    const collect = (checkSelf, checkChildren) => {
      const parts = [];
      const walk = (node, visHidden, isRoot) => {
        if (node.nodeType === 3) {
          if (visHidden) return;
          const t = String(node.nodeValue || "").replace(/\s+/g, " ").trim();
          if (t) parts.push(t);
          return;
        }
        if (node.nodeType !== 1) return;
        const nodeTag = tagOf(node);
        if (skipControls && (["input", "select", "textarea", "button", "output"].includes(nodeTag)
            || isContentEditableEl(node) || node.getAttribute("role") === "textbox")) return;
        if (skipLive && !isRoot) {
          const live = String(node.getAttribute?.("aria-live") || "").trim().toLowerCase();
          const role = String(node.getAttribute?.("role") || "").trim().toLowerCase();
          if ((live && live !== "off")
              || ["status", "alert", "log", "progressbar", "timer"].includes(role)
              || ["output", "progress", "meter"].includes(nodeTag)) {
            return;
          }
        }
        let nextHidden = visHidden;
        if (isRoot ? checkSelf : checkChildren) {
          if (node.hidden) return;
          const cs = window.getComputedStyle(node);
          if (cs) {
            if (cs.display === "none") return;
            if (cs.visibility === "hidden" || cs.visibility === "collapse") nextHidden = true;
            else if (cs.visibility === "visible") nextHidden = false;
          }
        }
        for (const child of node.childNodes) walk(child, nextHidden, false);
      };
      walk(rootEl, false, true);
      return parts.join(" ").replace(/\s+/g, " ").trim();
    };
    return collect(true, true) || collect(false, true) || collect(false, false);
  }

  function resolveNativeLabelText(node) {
    const root = node.getRootNode?.();
    const parts = [];
    if (node.labels && node.labels.length) {
      for (const lbl of node.labels) {
        const t = visibleTextOf(lbl, true);
        if (t) parts.push(t);
      }
    } else if (node.id) {
      const esc = cssEscape(node.id);
      const lbl = (root && typeof root.querySelector === "function"
        ? root.querySelector(`label[for="${esc}"]`)
        : null) || document.querySelector(`label[for="${esc}"]`);
      if (lbl) {
        const t = visibleTextOf(lbl, true);
        if (t) parts.push(t);
      }
    }
    return parts.join(" ");
  }

  function resolveExplicitLabelParts(node) {
    const root = node.getRootNode?.();
    const labelledBy = (node.getAttribute?.("aria-labelledby") || "")
      .trim().split(/\s+/).filter(Boolean)
      .map(id => {
        const ref = (root && typeof root.getElementById === "function" ? root.getElementById(id) : null)
          || document.getElementById(id);
        return ref ? visibleTextOf(ref, true) : "";
      }).filter(Boolean).join(" ");
    const ariaLabel = String(node.getAttribute?.("aria-label") || "").replace(/\s+/g, " ").trim();
    const explicitLabel = resolveNativeLabelText(node);
    const titleAttr = String(node.getAttribute?.("title") || "").replace(/\s+/g, " ").trim();
    return { labelledBy, ariaLabel, explicitLabel, titleAttr };
  }

  function controlSignature(node) {
    return [tagOf(node), node.type, node.name, node.id, node.getAttribute("autocomplete")];
  }

  // A snapshot UID can follow a replacement node. A prepared field cannot.
  // Keep only an opaque per-document revision in plans and broker field IDs.
  const fieldIdentities = store.fieldIdentities ||= new WeakMap();
  function fieldIdentity(el) {
    const target = editableTarget(el);
    const signature = JSON.stringify(
      target === el
        ? controlSignature(target)
        : [controlSignature(el), controlSignature(target)]
    );
    const old = fieldIdentities.get(el);
    if (old && old.target === target && old.form === target.form && old.signature === signature) return old.token;
    const token = String(store.nextFieldIdentity = (store.nextFieldIdentity || 0) + 1);
    fieldIdentities.set(el, { target, form: target.form, signature, token });
    return token;
  }

  // One entry per live document. Keep output state (values, validation policy,
  // purpose) out of the fingerprint and never use it to authorize a write.
  const scanForm = """ + LIVE_DOM_EXTRACT_JS + r""";
  const formNodes = "form,input,textarea,select,button,iframe,fieldset,label,legend,dialog,style,link,[contenteditable],[role]";
  const formAttrs = [
    "name", "id", "type", "form", "for", "autocomplete", "role", "contenteditable",
    "required", "disabled", "readonly", "hidden", "open", "style", "class", "src",
    "title", "inputmode", "maxlength", "data-section", "data-placeholder", "placeholder",
    "aria-placeholder", "aria-label", "aria-labelledby", "aria-hidden", "aria-disabled",
    "aria-required", "aria-invalid", "aria-modal", "aria-live"
  ];
  let cachedForm, formObserver;
  function clearForm() {
    cachedForm = null;
    formObserver.disconnect();
  }

  function formChanged(records, labelIds) {
    for (const r of records) {
      if (r.type === "attributes") return true;
      const parent = r.target.nodeType === 1 ? r.target : r.target.parentElement;
      if (parent?.closest("label,legend,button,[role=button],style")) return true;
      if (labelIds.size) {
        for (let el = parent; el; el = el.parentElement) if (labelIds.has(el.id)) return true;
      }
      if (r.type !== "childList") continue;
      for (const node of [...r.addedNodes, ...r.removedNodes]) {
        if (node.nodeType !== 1) continue;
        if (node.shadowRoot || node.matches(formNodes) || node.querySelector(formNodes)) return true;
        if (labelIds.size && (labelIds.has(node.id) || [...node.querySelectorAll("[id]")].some(el => labelIds.has(el.id)))) return true;
      }
    }
    return false;
  }

  function watchForm(root) {
    formObserver.observe(root, { subtree: true, childList: true, characterData: true, attributeFilter: formAttrs });
  }

  function formFingerprint(structure) {
    const bytes = new TextEncoder().encode(JSON.stringify([location.origin, structure]));
    let h1 = 0x811c9dc5, h2 = 0x9e3779b9;
    for (const byte of bytes) {
      h1 = Math.imul(h1 ^ byte, 0x01000193);
      h2 = Math.imul(h2 ^ byte, 0x85ebca6b);
    }
    return (h1 >>> 0).toString(16).padStart(8, "0") + (h2 >>> 0).toString(16).padStart(8, "0");
  }

  const emptyChoices = new Set(["", "select", "select...", "choose", "choose...", "--", "none", "please select"]);
  function withDefault(field) {
    const el = uidToRef.get(field.uid).deref();
    const tag = tagOf(el);
    if (tag === "select") {
      if (el.selectedIndex <= 0 || emptyChoices.has(el.value.trim().toLowerCase()) ||
          emptyChoices.has((el.selectedOptions[0]?.textContent || "").trim().toLowerCase())) return field;
    } else if ((tag !== "input" && tag !== "textarea") || ["checkbox", "radio"].includes(field.type) ||
               !el.value.trim()) return field;
    return { ...field, page_default: true, value_state: "page_default" };
  }

  function prepareAutofill({ selector = "", chromeTabId, documentId } = {}) {
    if (!formObserver) {
      formObserver = new MutationObserver(records => {
        if (cachedForm && formChanged(records, cachedForm.labelIds)) clearForm();
      });
      const leave = () => {
        clearForm();
        store.waitDocument = Math.random().toString(36).slice(2);
      };
      window.addEventListener("pagehide", leave, true);
      // Replacing the current history entry invalidates the scan, not the live fields.
      window.navigation?.addEventListener("currententrychange", event => {
        if (event.navigationType === "replace") clearForm();
        else leave();
      });
      window.addEventListener("resize", clearForm);
    }
    const sel = String(selector || "").trim();
    const scope = sel ? document.querySelector(sel) || document : document;
    const { href, origin } = location;
    const token = store.waitDocument;
    // takeRecords also covers synchronous reads in the same task as a mutation.
    const hit = !!cachedForm && cachedForm.doc === document && cachedForm.href === href &&
      cachedForm.origin === origin && cachedForm.token === token && cachedForm.scope === scope &&
      cachedForm.selector === sel && cachedForm.chromeTabId === chromeTabId &&
      cachedForm.documentId === documentId && !formChanged(formObserver.takeRecords(), cachedForm.labelIds);
    if (!hit) {
      clearForm();
      watchForm(document);
      const { data, structure, labelIds } = scanForm(scope, watchForm);
      cachedForm = { doc: document, href, origin, token, scope, selector: sel, chromeTabId, documentId,
        data, labelIds, fingerprint: formFingerprint(structure) };
    }
    const { data, fingerprint } = cachedForm;
    return {
      ...data, fields: data.fields.map(withDefault), url: href, formDocument: token, documentToken: token,
      chromeTabId, documentId, formFingerprint: fingerprint, cacheHit: hit, structureUnchanged: hit
    };
  }

  function checkFormTarget(formTarget) {
    if (!formTarget) return;
    if (location.origin !== formTarget.origin) {
      throw new Error("Form target origin mismatch");
    }
    if (formTarget.document && formTarget.document !== store.waitDocument) {
      throw new Error("Autofill document changed. Prepare the form again.");
    }
  }

  async function setNativeValue(el, value, append, writes, expectedField, formTarget, focusFirst = false) {
    checkFormTarget(formTarget);
    const target = editableTarget(el);

    if (expectedField && fieldIdentity(el) !== expectedField) throw new Error("Autofill field changed");
    const initialForm = target.form;
    const checkField = () => {
      if (!el.isConnected || editableTarget(el) !== target || target.form !== initialForm
          || (expectedField && fieldIdentity(el) !== expectedField)) {
        throw new Error("Autofill field changed");
      }
    };
    if (focusFirst || isContentEditableEl(target)) {
      (isContentEditableEl(target) ? target : el).focus({ preventScroll: true });
      checkFormTarget(formTarget);
      checkField();
    }
    const choice = tagOf(target) === "input" && ["checkbox", "radio"].includes(target.type);
    const disabled = () => target.disabled || target.readOnly || target.matches?.(':disabled,[aria-disabled="true"]');
    if (disabled() || !target.isConnected) {
      throw new Error(choice ? `Choice is disabled: ${target.name}` : "Field is disabled or read-only");
    }
    const verify = async (accepted, message = "Field rejected the value") => {
      // Let input/change listeners and their queued microtasks settle before
      // the next step, even when that step is in the same in-page batch.
      await new Promise(resolve => setTimeout(resolve, 0));
      checkFormTarget(formTarget);
      const check = () => {
        checkField();
        if (target.isConnected === false || disabled() || !accepted()) throw new Error(message);
      };
      check();
      writes.set(target, check);
      store.mutationSeq++;
      return check;
    };
    if (choice && typeof value === "boolean") {
      const option = target.value;
      if (target.checked !== value) {
        if (target.type === "radio" && !value) {
          target.checked = false;
          target.dispatchEvent(new Event("input", { bubbles: true }));
          target.dispatchEvent(new Event("change", { bubbles: true }));
        } else {
          target.click();
        }
      }
      return verify(() => target.checked === value && target.value === option,
        `Form rejected choice: ${target.name}`);
    }
    if (tagOf(target) === "button" || (tagOf(target) === "input" &&
        ["submit", "button", "reset", "image", "radio", "checkbox"].includes(target.type))) {
      throw new Error("Target is not an editable field");
    }
    const strVal = String(value ?? "");
    if (isContentEditableEl(target)) {
      const selectContents = (collapseToEnd) => {
        const sel = window.getSelection && window.getSelection();
        if (sel) {
          const range = document.createRange();
          range.selectNodeContents(target);
          if (collapseToEnd) range.collapse(false);
          sel.removeAllRanges();
          sel.addRange(range);
        }
      };
      const normWs = (s) => String(s || "").replace(/\s+/g, " ").trim();
      const editorText = () => target.innerText ?? target.textContent ?? "";
      const previous = editorText();
      const prevNorm = normWs(previous);
      const expected = (append && prevNorm ? previous : "") + strVal;
      // Rich editors can represent a single paragraph break as two line feeds.
      const rendered = s => s.replace(/\r\n?/g, "\n").replace(/\u00a0/g, " ").replace(/\n+/g, "\n");
      const finishEdit = () => {
        target.dispatchEvent(new Event("change", { bubbles: true }));
        return verify(() => isContentEditableEl(target) && rendered(editorText()) === rendered(expected));
      };
      if (prevNorm.length > 0) {
        selectContents(append);
      }
      if (!append && prevNorm.length > 0) {
        const delBi = new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "deleteContentBackward", data: null });
        target.dispatchEvent(delBi);
        if (normWs(target.innerText || target.textContent || "").length > 0) {
          selectContents(false);
          try {
            document.execCommand("delete", false, null);
          } catch (_) {}
        }
        if (normWs(target.innerText || target.textContent || "").length > 0) {
          const leaves = target.querySelectorAll ? target.querySelectorAll("[data-text='true']") : [];
          if (leaves && leaves.length === 1) {
            leaves[0].textContent = "";
          } else {
            target.textContent = "";
          }
          target.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "deleteContentBackward", data: null }));
        }
      }
      if (strVal.length > 0) {
        const expNorm = normWs(strVal);
        const expectedFullNorm = append && prevNorm.length > 0 ? normWs(prevNorm + " " + expNorm) : expNorm;
        const baseLen = append ? prevNorm.length : 0;
        const isRichEditor = Boolean(
          (target.closest && target.closest("[data-contents], .DraftEditor-root, [data-lexical-editor], .ProseMirror"))
          || (target.querySelector && target.querySelector("[data-contents], [data-text='true'], [data-lexical-text]"))
        );
        if (append && prevNorm.length > 0) {
          selectContents(true);
        }
        if (strVal.includes("\n") || isRichEditor) {
          let pasteHandled = false;
          try {
            const dt = new DataTransfer();
            dt.setData("text/plain", strVal);
            const pasteEv = new ClipboardEvent("paste", {
              clipboardData: dt,
              bubbles: true,
              cancelable: true
            });
            pasteHandled = !target.dispatchEvent(pasteEv);
          } catch (_) {}
          const afterPasteNorm = normWs(target.innerText || target.textContent || "");
          if (pasteHandled || afterPasteNorm.length > baseLen) {
            return finishEdit();
          }
        }
        const bi = new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "insertText", data: strVal });
        const biHandled = !target.dispatchEvent(bi);
        const afterBiNorm = normWs(target.innerText || target.textContent || "");
        const okAfterBi = biHandled || (
          append
            ? (afterBiNorm === expectedFullNorm || (afterBiNorm.endsWith(expNorm) && afterBiNorm.length > prevNorm.length))
            : (afterBiNorm === expNorm || afterBiNorm.length > 0)
        );
        let inserted = okAfterBi;
        if (!okAfterBi) {
          if (append && prevNorm.length > 0) {
            selectContents(true);
          }
          try {
            inserted = Boolean(document.execCommand("insertText", false, strVal));
          } catch (_) {}
        }
        const afterExecNorm = normWs(target.innerText || target.textContent || "");
        const okAfterExec = append ? afterExecNorm.endsWith(expNorm) : (afterExecNorm === expNorm || afterExecNorm.length > 0);
        if (!inserted && !okAfterExec) {
          const leaf = target.querySelector && target.querySelector("[data-text='true']");
          if (leaf) {
            leaf.textContent = append ? ((leaf.textContent || "") + strVal) : strVal;
          } else {
            target.textContent = append ? ((target.textContent || "") + strVal) : strVal;
          }
          target.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: strVal }));
        }
      }
      return finishEdit();
    }

    const tag = tagOf(target);
    const win = (target && target.ownerDocument && target.ownerDocument.defaultView) || window;
    if (tag === "select") {
      let matchedOption;
      if (target.options) {
        for (const opt of target.options) {
          if (opt.value === strVal || cleanStr(opt.text).toLowerCase() === strVal.toLowerCase()) {
            matchedOption = opt;
            break;
          }
        }
      }
      if (!matchedOption) throw new Error("Select option not found");
      if (matchedOption.disabled || matchedOption.matches?.(":disabled")) throw new Error("Select option is disabled");
      const matchedOptVal = matchedOption.value;
      const selProto = win.HTMLSelectElement && win.HTMLSelectElement.prototype;
      const selDesc = selProto ? Object.getOwnPropertyDescriptor(selProto, "value") : null;
      try {
        if (selDesc && selDesc.set) selDesc.set.call(target, matchedOptVal);
        else target.value = matchedOptVal;
      } catch (_) {
        target.value = matchedOptVal;
      }
      target.dispatchEvent(new Event("input", { bubbles: true }));
      target.dispatchEvent(new Event("change", { bubbles: true }));
      return verify(() => target.value === matchedOptVal && matchedOption.selected !== false
        && !matchedOption.disabled && !matchedOption.matches?.(":disabled"), "Select rejected the option");
    }

    const finalVal = append ? (String(target.value || "") + strVal) : strVal;
    if (tag === "input" || tag === "textarea") {
      const proto = tag === "textarea"
        ? (win.HTMLTextAreaElement && win.HTMLTextAreaElement.prototype)
        : (win.HTMLInputElement && win.HTMLInputElement.prototype);
      const desc = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
      try {
        if (desc && desc.set) {
          desc.set.call(target, finalVal);
        } else {
          target.value = finalVal;
        }
      } catch (_) {
        target.value = finalVal;
      }
      target.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, data: finalVal }));
      target.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
      let curRoot = target.getRootNode ? target.getRootNode() : null;
      while (curRoot && curRoot.host) {
        const host = curRoot.host;
        if (host && typeof host.tagName === "string" && host.tagName.includes("-")) {
          try {
            if ("value" in host && host.value !== finalVal) {
              host.value = finalVal;
            }
            host.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, data: finalVal }));
            host.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
          } catch (_) {}
        }
        curRoot = host.getRootNode ? host.getRootNode() : null;
      }
      return verify(() => target.value === finalVal);
    }

    throw new Error("Target is not an editable field");
  }

  async function waitQuietDom(quietMs = 5, maxWaitMs = 30) {
    const start = performance.now();
    let lastSeenSeq = store.mutationSeq;
    let lastChangeTime = start;
    while (performance.now() - start < maxWaitMs) {
      await new Promise(r => setTimeout(r, 6));
      if (store.mutationSeq !== lastSeenSeq) {
        lastSeenSeq = store.mutationSeq;
        lastChangeTime = performance.now();
      } else if (performance.now() - lastChangeTime >= quietMs) {
        break;
      }
    }
  }

  function getVisiblePageText() {
    if (!document.body) return "";
    return String(document.body.innerText || "");
  }

  function extractReadableText(selector = "", maxChars = 4000) {
    const cap = Math.max(120, Math.min(Number(maxChars || 4000), 32000));
    let root = null;
    const selStr = String(selector || "").trim();
    if (selStr) {
      root = resolveEl(selStr) || queryOneDeep(selStr);
      if (!root) throw new Error(`selector not found (${selStr})`);
    } else {
      const mainCands = document.querySelectorAll("dialog[open], [role='dialog'], [aria-modal='true'], main, [role='main'], article");
      for (const c of mainCands) {
        if (isVisible(c) && String(c.innerText || "").trim().length >= 20) {
          root = c;
          break;
        }
      }
      if (!root) root = document.body;
    }
    if (!root) return "";
    let raw = "";
    if (!selStr && root === document.body) {
      // Exclude boilerplate footer/nav when summarizing body without explicit selector
      const parts = [];
      for (const child of Array.from(root.children)) {
        const tag = tagOf(child);
        const role = child.getAttribute ? (child.getAttribute("role") || "") : "";
        if (tag === "script" || tag === "style" || tag === "noscript" || tag === "svg" || tag === "footer" || role === "contentinfo") {
          continue;
        }
        if (!isVisible(child)) continue;
        const ct = String(child.innerText || "").trim();
        if (ct) parts.push(ct);
      }
      raw = parts.length > 0 ? parts.join("\n") : String(root.innerText || "");
    } else {
      raw = String(root.innerText || root.textContent || "");
    }
    const cleaned = raw
      .split(/\r?\n/)
      .map(l => l.replace(/[ \t]+/g, " ").trim())
      .filter(Boolean)
      .join("\n");
    if (cleaned.length <= cap) return cleaned;
    return cleaned.slice(0, cap) + `\n[truncated: ${cap} of ${cleaned.length} chars]`;
  }

  function matchSingleSelectorOrUid(sel, requireVisible = true) {
    const s = String(sel || "").trim();
    if (!s) return false;
    if (!s.startsWith("@")) {
      try {
        const matches = queryAllDeep(s);
        if (matches.length) return !requireVisible || Array.prototype.some.call(matches, isVisible);
      } catch (_) {}
    }
    const el = resolveEl(s);
    return Boolean(el && (!requireVisible || isVisible(el)));
  }

  function inspectCaptchaChallenge() {
    const host = String(location.hostname || "").toLowerCase();
    const path = String(location.pathname || "");
    const title = String(document.title || "").trim();
    const base = {
      detected: false,
      kind: "",
      provider: "",
      stage: "",
      interstitial: false,
      solved: false,
      humanRequired: false,
      action: "none",
      host,
      path
    };
    const makeResult = (kind, provider, stage, extra = {}) => {
      const solved = Boolean(extra.solved);
      const out = {
        ...base,
        detected: true,
        kind,
        provider,
        stage,
        ...extra
      };
      out.solved = solved;
      out.humanRequired = !solved;
      out.action = solved ? "resume" : "solve_in_tab";
      if (!solved && !out.handoff) {
        out.handoff = {
          required: true,
          canResumeInSameTab: true,
        };
      }
      return out;
    };

    if ((host.startsWith("google.") || host.includes(".google.")) && path.startsWith("/sorry")) {
      return makeResult("google_sorry_captcha", "recaptcha", "interstitial", { interstitial: true });
    }
    if (/\/help\/bots(?:\.html|\/|$)/i.test(path)) {
      return makeResult("bot_block_page", "generic", "interstitial", { interstitial: true });
    }
    if (/\/captcha(?:-v\d+)?(?:\/|\.html|$)/i.test(path) || /\/cdn-cgi\/challenge-platform/i.test(path)) {
      return makeResult("captcha_interstitial", "generic", "interstitial", { interstitial: true });
    }
    if (
      (title === "Just a moment..." || title === "Attention Required! | Cloudflare")
      && document.querySelector("#challenge-running, #challenge-stage, .cf-turnstile, iframe[src*='challenges.cloudflare.com'], [name='cf-turnstile-response'], [name='cf_challenge_response']")
    ) {
      return makeResult("cloudflare_challenge", "cloudflare", "interstitial", { interstitial: true });
    }

    const frameRows = Array.from(queryAllDeep("iframe", document)).map((f) => {
      const vis = isVisible(f);
      const rect = vis ? getEffectiveRect(f) : { width: 0, height: 0 };
      return {
        visible: vis,
        w: Number(rect.width || 0),
        h: Number(rect.height || 0),
        src: resolveIframeSrc(f).toLowerCase(),
        label: cleanStr(f.getAttribute("title") || f.getAttribute("aria-label") || f.getAttribute("name") || "", 120).toLowerCase()
      };
    });
    const challengeSized = (row) => row.visible && row.w >= 140 && row.h >= 45;
    const widgetVisible = (sel) => {
      for (const el of Array.from(queryAllDeep(sel, document))) {
        const tag = String(el.tagName || "").toLowerCase();
        const rendered = tag === "frc-captcha" || el.childElementCount > 0 || String(el.textContent || "").trim().length > 0;
        if (isVisible(el) && rendered) return true;
      }
      return false;
    };
    const responseSolved = (names) => {
      const wanted = names.map(n => String(n).toLowerCase());
      for (const el of Array.from(queryAllDeep("textarea, input", document))) {
        const sig = [
          el.getAttribute("name"), el.getAttribute("id"), el.getAttribute("class")
        ].filter(Boolean).join(" ").toLowerCase();
        if (!wanted.some(n => sig.includes(n))) continue;
        if (String(el.value || "").trim().length >= 10) return true;
      }
      return false;
    };

    const reFrame = frameRows.find(row => (
      challengeSized(row)
      && row.src.includes("recaptcha")
      && (row.src.includes("/bframe") || (row.src.includes("/anchor") && !row.src.includes("size=invisible")))
    ));
    if (reFrame) {
      const stage = reFrame && (reFrame.src.includes("/bframe") || reFrame.h >= 160) ? "challenge" : "checkbox";
      return makeResult("recaptcha", "recaptcha", stage, {
        solved: responseSolved(["g-recaptcha-response"]),
        widget: "iframe"
      });
    }

    const hFrame = frameRows.find(row => challengeSized(row) && row.src.includes("hcaptcha.com"));
    if (hFrame) {
      return makeResult("hcaptcha", "hcaptcha", hFrame && hFrame.h >= 160 ? "challenge" : "checkbox", {
        solved: responseSolved(["h-captcha-response"]),
        widget: "iframe"
      });
    }

    const turnstileFrame = frameRows.find(row => challengeSized(row) && row.src.includes("challenges.cloudflare.com"));
    const turnstileResp = document.querySelector("[name='cf-turnstile-response'], input[id^='cf-chl-widget'][id$='_response']");
    const turnstileHost = (widgetVisible(".cf-turnstile[data-sitekey]") && (turnstileResp || document.querySelector("script[src*='turnstile']")))
      || (turnstileResp && turnstileHostClickTarget());
    if (turnstileFrame || turnstileHost) {
      return makeResult("cloudflare_turnstile", "cloudflare", "widget", {
        solved: responseSolved(["cf-turnstile-response"]),
        widget: turnstileFrame ? "iframe" : "dom"
      });
    }

    const arkoseFrame = frameRows.find(row => challengeSized(row) && (row.src.includes("arkoselabs") || row.src.includes("funcaptcha")));
    if (arkoseFrame || widgetVisible("[id*='funcaptcha' i], [class*='funcaptcha' i], [id*='arkose' i], [class*='arkose' i]")) {
      return makeResult("funcaptcha", "arkose", "widget", {
        solved: responseSolved(["fc-token", "funcaptcha-response", "funcaptcha-token", "arkose-token"]),
        widget: arkoseFrame ? "iframe" : "dom"
      });
    }

    const friendlyFrame = frameRows.find(row => challengeSized(row) && row.src.includes("friendlycaptcha"));
    if (friendlyFrame || widgetVisible("frc-captcha, div.frc-captcha")) {
      return makeResult("friendly_captcha", "friendlycaptcha", "widget", {
        solved: responseSolved(["frc-captcha-solution", "frc-captcha-response"]),
        widget: friendlyFrame ? "iframe" : "dom"
      });
    }

    const mtFrame = frameRows.find(row => challengeSized(row) && row.src.includes("mtcaptcha"));
    if (mtFrame || widgetVisible("div.mtcaptcha, [id*='mtcaptcha' i]")) {
      return makeResult("mtcaptcha", "mtcaptcha", "widget", {
        solved: responseSolved(["mtcaptcha-verifiedtoken", "mtcaptcha-response"]),
        widget: mtFrame ? "iframe" : "dom"
      });
    }

    const dataDomeFrame = frameRows.find(row => challengeSized(row) && (row.src.includes("captcha.datadome") || row.src.includes("dd.datadome") || row.src.includes("captcha-delivery.com")));
    if (dataDomeFrame) {
      return makeResult("datadome", "datadome", "widget", { widget: "iframe" });
    }

    const awsWafFrame = frameRows.find(row => challengeSized(row) && row.src.includes("awswaf.com"));
    if (awsWafFrame || widgetVisible("[id*='aws-waf-captcha' i], [class*='aws-waf-captcha' i]")) {
      return makeResult("aws_waf", "aws", "widget", {
        solved: responseSolved(["aws-waf-token"]),
        widget: awsWafFrame ? "iframe" : "dom"
      });
    }

    const geetestFrame = frameRows.find(row => challengeSized(row) && row.src.includes("geetest"));
    if (geetestFrame || widgetVisible("[id*='geetest' i], [class*='geetest' i]")) {
      return makeResult("geetest", "geetest", "widget", {
        widget: geetestFrame ? "iframe" : "dom"
      });
    }

    const genericFrame = frameRows.find(row => (
      challengeSized(row)
      && !row.src.includes("recaptcha")
      && !row.src.includes("hcaptcha.com")
      && !row.src.includes("challenges.cloudflare.com")
      && !row.src.includes("arkoselabs")
      && !row.src.includes("funcaptcha")
      && !row.src.includes("geetest")
      && /\bcaptcha\b|robot|verify.*human|human.*verify/.test(`${row.label} ${row.src}`)
    ));
    if (genericFrame) {
      return makeResult("captcha_widget", "generic", "widget", {
        widget: "iframe"
      });
    }

    let captchaControlVisible = false;
    for (const el of Array.from(queryAllDeep("input[name*='captcha' i], input[id*='captcha' i], textarea[name*='captcha' i], img[src*='captcha' i], img[alt*='captcha' i]", document))) {
      if (!isVisible(el)) continue;
      const nm = String(el.getAttribute("name") || el.id || "").toLowerCase();
      if (/^(g-recaptcha|h-captcha|cf-turnstile)-response/.test(nm)) continue;
      if (el.tagName === "IMG") {
        const src = String(el.getAttribute("src") || el.src || "").toLowerCase();
        if (/\.svg(\?|#|$)/.test(src) || /logo|icon|brand|flag/.test(src)) continue;
      }
      captchaControlVisible = true;
      break;
    }
    if (captchaControlVisible) {
      return makeResult("captcha_widget", "generic", "widget", { widget: "dom" });
    }

    return base;
  }

  function captchaHandoffPayload() {
    const cap = inspectCaptchaChallenge();
    return cap.detected && cap.humanRequired ? cap : null;
  }

  function captchaSolveFrames() {
    const rows = [];
    for (const f of Array.from(queryAllDeep("iframe", document))) {
      if (!isVisible(f)) continue;
      const rect = getEffectiveRect(f);
      const w = Number(rect.width || 0);
      const h = Number(rect.height || 0);
      if (w < 60 || h < 30) continue;
      const src = resolveIframeSrc(f);
      const left = Number(rect.left ?? rect.x ?? 0);
      const top = Number(rect.top ?? rect.y ?? 0);
      rows.push({ src: src.toLowerCase(), rawSrc: src, x: left, y: top, w, h, cy: top + h / 2 });
    }
    return rows;
  }

  function isSubmitLikeEl(el) {
    const btn = el && el.closest ? (el.closest("button, input[type='submit'], input[type='image'], [role='button'], a") || el) : el;
    if (!btn) return false;
    const tag = tagOf(btn);
    const type = String(btn.getAttribute && btn.getAttribute("type") || "").toLowerCase();
    if ((tag === "input" && (type === "submit" || type === "image")) || (tag === "button" && (type === "submit" || (!type && btn.form)))) return true;
    const label = cleanStr(`${btn.innerText || ""} ${btn.value || ""} ${btn.getAttribute && (btn.getAttribute("aria-label") || "") || ""}`, 80).toLowerCase();
    return /\b(submit|sign ?in|log ?in|sign ?up|register|enrol+|continue|next|confirm|send|verify|search|book|pay|place order)\b|送信|登録|確認|提交|登录|注册/.test(label);
  }

  function captchaClickTarget(cap) {
    if (!cap || !cap.detected || !cap.humanRequired) return null;
    const kind = String(cap.kind || cap.provider || "");
    if (String(cap.stage || "") === "challenge") return null;
    const rows = captchaSolveFrames();
    const challengeOpen = rows.some(r => (
      (r.src.includes("recaptcha") && r.src.includes("/bframe") && r.w >= 200)
      || (r.src.includes("hcaptcha.com") && r.h >= 160)
    ));
    if (challengeOpen) return null;
    const pick = (pred) => {
      const row = rows.find(r => pred(r) && r.w >= 140 && r.h >= 45);
      if (!row) return null;
      return { x: +(row.x + Math.min(30, row.w / 4)).toFixed(2), y: +row.cy.toFixed(2) };
    };
    if (kind === "recaptcha" || kind === "google_sorry_captcha") {
      return pick(r => r.src.includes("recaptcha") && r.src.includes("/anchor") && !r.src.includes("size=invisible"));
    }
    if (kind === "hcaptcha") return pick(r => r.src.includes("hcaptcha.com"));
    if (kind === "cloudflare_turnstile" || kind === "cloudflare_challenge") {
      return pick(r => r.src.includes("challenges.cloudflare.com")) || turnstileHostClickTarget();
    }
    return null;
  }

  // Cloudflare renders the Turnstile iframe inside a closed shadow root, so it
  // is invisible to iframe queries. Its light-DOM host still has the widget's
  // geometry: the checkbox sits ~28px from the widget's left edge, vertically
  // centered in the 65px widget.
  function turnstileHostClickTarget() {
    const starts = Array.from(document.querySelectorAll("[name='cf-turnstile-response'], [name='cf_challenge_response'], input[id^='cf-chl-widget'][id$='_response']")).map(el => el.parentElement);
    starts.push(...Array.from(document.querySelectorAll(".cf-turnstile")));
    let best = null;
    for (let host of starts) {
      for (let depth = 0; host && host !== document.body && depth < 4; depth++, host = host.parentElement) {
        const r = getEffectiveRect(host);
        if (r.width < 150 || r.height < 50 || !isVisible(host)) continue;
        if (!best || Math.abs(r.width - 300) < Math.abs(best.r.width - 300)) best = { host, r };
        break;
      }
    }
    if (!best) return null;
    const { host, r } = best;
    const cs = getComputedStyle(host);
    const centered = r.width > 320 && (cs.textAlign === "center" || cs.justifyContent === "center");
    const left = r.left + (centered ? (r.width - 300) / 2 : 0);
    return { x: +(left + 28).toFixed(2), y: +(r.top + Math.min(r.height, 65) / 2).toFixed(2) };
  }


  function extractCaptchaSolveInfo(cap) {
    const info = {
      kind: String((cap && (cap.kind || cap.provider)) || ""),
      pageurl: location.href,
      sitekey: "",
      action: "",
      dataCallback: "",
      enterprise: false
    };
    const rows = captchaSolveFrames();
    const attrSitekey = (sel) => {
      for (const el of Array.from(queryAllDeep(sel, document))) {
        const k = cleanStr(el.getAttribute("data-sitekey") || "", 200);
        if (k) return k;
      }
      return "";
    };
    const urlKey = (row, names) => {
      try {
        const u = new URL(row.rawSrc);
        for (const n of names) {
          const v = u.searchParams.get(n);
          if (v) return v;
        }
      } catch (_) {}
      return "";
    };
    if (info.kind === "recaptcha" || info.kind === "google_sorry_captcha") {
      info.sitekey = attrSitekey(".g-recaptcha[data-sitekey]");
      const row = rows.find(r => r.src.includes("recaptcha"));
      if (!info.sitekey && row) info.sitekey = urlKey(row, ["k", "sitekey"]);
      if (row) info.enterprise = row.rawSrc.includes("enterprise");
      const cb = document.querySelector(".g-recaptcha[data-callback]");
      if (cb) info.dataCallback = cleanStr(cb.getAttribute("data-callback"), 200);
      const act = document.querySelector(".g-recaptcha[data-action]");
      if (act) info.action = cleanStr(act.getAttribute("data-action"), 200);
      const ds = document.querySelector(".g-recaptcha[data-s]");
      if (ds) info.dataS = cleanStr(ds.getAttribute("data-s"), 4000);
      if (row) info.sa = urlKey(row, ["sa"]);
    } else if (info.kind === "hcaptcha") {
      info.sitekey = attrSitekey(".h-captcha[data-sitekey]");
      const row = rows.find(r => r.src.includes("hcaptcha.com"));
      if (!info.sitekey && row) info.sitekey = urlKey(row, ["sitekey", "k"]);
      const cb = document.querySelector(".h-captcha[data-callback]");
      if (cb) info.dataCallback = cleanStr(cb.getAttribute("data-callback"), 200);
    } else if (info.kind === "cloudflare_turnstile" || info.kind === "cloudflare_challenge") {
      info.sitekey = attrSitekey(".cf-turnstile[data-sitekey]");
      const cb = document.querySelector(".cf-turnstile[data-callback]");
      if (cb) info.dataCallback = cleanStr(cb.getAttribute("data-callback"), 200);
      const ts = document.querySelector(".cf-turnstile[data-sitekey]");
      if (ts) {
        info.action = cleanStr(ts.getAttribute("data-action") || "", 200);
        info.cdata = cleanStr(ts.getAttribute("data-cdata") || "", 400);
      }
    }
    return info;
  }

  function injectCaptchaToken(kind, token) {
    const out = { fields: 0, callback: false };
    if (!token) return out;
    const kindNorm = String(kind || "recaptcha");
    const names = kindNorm === "hcaptcha"
      ? ["h-captcha-response", "g-recaptcha-response"]
      : (kindNorm === "cloudflare_turnstile" || kindNorm === "cloudflare_challenge")
        ? ["cf-turnstile-response"]
        : kindNorm === "funcaptcha"
          ? ["fc-token", "funcaptcha-response", "funcaptcha-token"]
          : ["g-recaptcha-response"];
    const wanted = names.map(n => n.toLowerCase());
    for (const el of Array.from(queryAllDeep("textarea, input", document))) {
      const sig = [el.getAttribute("name"), el.getAttribute("id"), el.getAttribute("class")].filter(Boolean).join(" ").toLowerCase();
      if (!wanted.some(n => sig.includes(n))) continue;
      try {
        const proto = Object.getPrototypeOf(el);
        const setter = proto && Object.getOwnPropertyDescriptor(proto, "value");
        if (setter && setter.set) setter.set.call(el, token);
        else el.value = token;
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        out.fields++;
      } catch (_) {}
    }
    const callNamed = (name) => {
      const clean = cleanStr(name || "", 300);
      if (!clean) return false;
      try {
        let fn = window[clean];
        if (typeof fn !== "function" && clean.includes(".")) {
          fn = clean.split(".").reduce((o, part) => (o && typeof o === "object" ? o[part] : undefined), window);
        }
        if (typeof fn === "function") {
          fn(token);
          return true;
        }
      } catch (_) {}
      return false;
    };
    for (const el of Array.from(queryAllDeep("[data-callback]", document))) {
      if (callNamed(el.getAttribute("data-callback"))) out.callback = true;
    }
    if (kindNorm === "recaptcha" || kindNorm === "google_sorry_captcha" || kindNorm === "hcaptcha") {
      try {
        const cfg = window.___grecaptcha_cfg;
        if (cfg && cfg.clients) {
          const seen = new Set();
          const visit = (obj, depth) => {
            if (depth > 6 || !obj || typeof obj !== "object" || seen.has(obj)) return;
            seen.add(obj);
            for (const k of Object.keys(obj)) {
              const v = obj[k];
              if (k === "callback" || k === "success-callback") {
                if (typeof v === "function") {
                  try { v(token); out.callback = true; } catch (_) {}
                } else if (typeof v === "string" && callNamed(v)) {
                  out.callback = true;
                }
              } else if (v && typeof v === "object") {
                visit(v, depth + 1);
              }
            }
          };
          for (const client of Object.values(cfg.clients)) visit(client, 0);
        }
      } catch (_) {}
    }
    return out;
  }

  function detectBotChallenge(descLower = "", includeTurnstile = false) {
    if (
      descLower.includes("sorry")
      || descLower.includes("captcha")
      || descLower.includes("challenge")
      || descLower.includes("bots")
    ) {
      return "";
    }
    const cap = inspectCaptchaChallenge();
    if (cap.kind === "cloudflare_turnstile" && !includeTurnstile) return "";
    return cap.detected && cap.humanRequired ? cap.kind : "";
  }

  const CJK_TC_TO_SC = {
    "饋": "馈", "頂": "顶", "選": "选", "評": "评", "論": "论", "發": "发", "訊": "讯", "錄": "录",
    "賬": "账", "帳": "帐", "號": "号", "傳": "传", "設": "设", "編": "编", "輯": "辑", "刪": "删",
    "確": "确", "認": "认", "繼": "继", "續": "续", "開": "开", "處": "处", "綜": "综", "討": "讨",
    "視": "视", "頻": "频", "訂": "订", "閱": "阅", "載": "载", "尋": "寻", "關": "关", "閉": "闭",
    "儲": "储", "顯": "显", "隱": "隐", "權": "权", "網": "网", "標": "标", "籤": "签", "點": "点",
    "擊": "击", "連": "连", "換": "换", "題": "题", "頁": "页", "檢": "检", "復": "复", "診": "诊",
    "裝": "装", "無": "无", "錯": "错", "誤": "误", "敗": "败", "戶": "户", "碼": "码", "鍵": "键",
    "盤": "盘", "圖": "图", "檔": "档", "資": "资", "夾": "夹", "歷": "历", "記": "记", "書": "书",
    "導": "导", "匯": "汇", "庫": "库", "購": "购", "買": "买", "賣": "卖", "價": "价", "錢": "钱",
    "單": "单", "貨": "货", "運": "运", "郵": "邮", "電": "电", "話": "话", "語": "语", "體": "体",
    "簡": "简", "時": "时", "間": "间", "進": "进", "這": "这", "個": "个", "們": "们", "為": "为",
    "與": "与", "對": "对", "從": "从", "後": "后", "來": "来", "說": "说", "請": "请", "試": "试",
    "驗": "验", "證": "证", "結": "结", "條": "条", "項": "项", "數": "数", "據": "据", "檔": "档"
  };

  function foldCjk(str) {
    const s = String(str || "");
    if (!/[\u4e00-\u9fff]/.test(s)) return s;
    let out = "";
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      out += CJK_TC_TO_SC[ch] || ch;
    }
    return out;
  }

  function parseRegexLiteral(pat) {
    const s = String(pat || "");
    const m = s.match(/^\/(.+)\/([gimsuy]*)$/);
    if (!m) return null;
    try {
      return new RegExp(m[1], m[2] || "i");
    } catch (_) {
      return null;
    }
  }

  function matchTextPattern(pat, rawPage, pageLower, pageFolded) {
    const re = parseRegexLiteral(pat);
    if (re) {
      return re.test(rawPage) || re.test(pageFolded);
    }
    const pl = String(pat || "").toLowerCase();
    if (!pl) return false;
    if (pageLower.includes(pl)) return true;
    const folded = foldCjk(pl);
    return folded !== pl ? pageFolded.includes(folded) : pageFolded.includes(pl);
  }

  class CspCompileError extends Error {}

  function isCspEvalError(err) {
    const msg = String((err && err.message) || err || "");
    return Boolean(
      (err && err.name === "EvalError")
      || msg.includes("Content Security Policy")
      || msg.includes("unsafe-eval")
      || msg.includes("TrustedScript")
    );
  }

  const AUTH_PATH_RE = /(?:^|\/)(?:account\/|accounts\/|user\/|users\/)?(?:log[-_]?in|sign[-_]?in|auth\/login|oauth\/authorize|sso\/login|session\/new)(?:\/|$)/i;
  const AUTH_HOST_RE = /^(?:accounts|login|signin|sign-in|auth|sso|id)\./i;

  function detectLoginRedirect(descLower = "", elapsedMs = 0, intendedUrl = "") {
    if (elapsedMs < 1000 || document.readyState !== "complete" || store.navigating) return "";
    if (!intendedUrl || !/^https?:\/\//i.test(String(intendedUrl))) return "";
    if (/(?:log\s*in|sign\s*in|login|signin|password|passwd|otp|2fa|mfa|oauth|sso|auth|登录|登入|登錄)/i.test(descLower)) {
      return "";
    }
    let intendedParsed = null;
    try { intendedParsed = new URL(String(intendedUrl)); } catch (_) { return ""; }
    const intHost = String(intendedParsed.hostname || "").toLowerCase();
    const intPath = String(intendedParsed.pathname || "");
    if (AUTH_PATH_RE.test(intPath) || AUTH_HOST_RE.test(intHost)) return "";
    const curHost = String(location.hostname || "").toLowerCase();
    const curPath = String(location.pathname || "");
    if (AUTH_PATH_RE.test(curPath)) {
      return `login_path(${curHost}${curPath})`;
    }
    if (AUTH_HOST_RE.test(curHost) && curHost !== intHost) {
      return `login_host(${curHost}${curPath})`;
    }
    return "";
  }

  function detectTerminalErrorPage(descLower = "", elapsedMs = 0) {
    if (elapsedMs < 1200 || document.readyState !== "complete" || store.navigating) return "";
    if (/\b(404|422|500|502|503|504|error|not found)\b/.test(descLower)) return "";
    const path = String(location.pathname || "").toLowerCase();
    const title = String(document.title || "").trim();
    if (/^\/404(?:\.html|\/)?$/.test(path)) {
      return "http_404_path";
    }
    const statusMatch = title.match(/(?:^|\s|[-|—–:])(404|422|500|502|503|504)(?:\s|$|[-|—–:])/);
    if (statusMatch) {
      return `http_${statusMatch[1]}_title`;
    }
    if (/\bpage not found\b/i.test(title)) {
      const bodyLen = document.body ? String(document.body.innerText || "").trim().length : 0;
      if (bodyLen < 2500) return "page_not_found";
    }
    return "";
  }

  function summarizeWaitTimeoutContext() {
    const parts = [];
    const title = cleanStr(document.title || "", 60);
    if (title) parts.push(`title=${JSON.stringify(title)}`);
    const headCands = document.querySelectorAll("h1, h2, [role='alert'], [role='heading']");
    for (const h of headCands) {
      if (!isVisible(h)) continue;
      const ht = cleanStr(h.innerText || h.textContent || "", 70);
      if (ht && ht !== title) {
        parts.push(`heading=${JSON.stringify(ht)}`);
        break;
      }
    }
    return parts.length > 0 ? ` [${parts.join(", ")}]` : "";
  }

  // Serialized along with the read so CSP fallback observes the same document
  // and deadline. A truthy envelope ends polling even for false, null or 0.
  async function sampleCondition(read, token, deadline, typed) {
    const current = () => window.__fmuStore?.waitDocument === token && !window.__fmuStore.navigating;
    if (!current()) return { waitError: "wait interrupted by navigation" };
    const left = deadline - performance.now();
    const timeout = { waitError: "wait timed out" };
    if (left <= 0) return timeout;
    let timer;
    try {
      const value = await Promise.race([
        read().then(v => typeof v === "function" ? v() : v),
        new Promise(resolve => { timer = setTimeout(() => resolve(timeout), left); })
      ]);
      if (!current()) return { waitError: "wait interrupted by navigation" };
      if (value === timeout || performance.now() >= deadline) return timeout;
      if (typed ? value === undefined : !value) return false;
      return { confirmed: true, value: typed ? value : true };
    } finally {
      clearTimeout(timer);
    }
  }

  async function waitForCondition(s, intendedUrl = "", waitOpts = {}) {
    if (typeof waitOpts === "boolean") waitOpts = { defaultHandoff: waitOpts };
    const defaultCaptchaHandoff = Boolean(waitOpts.defaultHandoff);
    const captchaSolverAvailable = Boolean(waitOpts.solverAvailable);
    const canCaptchaClick = Boolean(waitOpts.canCdpClick);
    const rawTimeout = s.timeoutMs ?? (s.timeout != null ? (Number(s.timeout) > 0 && Number(s.timeout) <= 120 ? Number(s.timeout) * 1000 : Number(s.timeout)) : (s.ms ?? 5000));
    const timeoutMs = Math.max(0, Math.min(Number(rawTimeout), 120000));
    const requireVisible = String(s.state || "visible").toLowerCase() !== "attached";
    const wantUrl = s.url !== undefined ? String(s.url) : "";
    const wantSel = s.selector !== undefined ? String(s.selector) : "";
    let wantJs = s.js !== undefined ? String(s.js) : (s.expr !== undefined ? String(s.expr) : "");
    const wantChangeJs = s.changeJs !== undefined ? String(s.changeJs) : (s.changeExpr !== undefined ? String(s.changeExpr) : "");
    const customIntervalMs = s.intervalMs != null ? Math.max(50, Math.min(Number(s.intervalMs) || 250, 5000)) : 0;
    const invertFlag = s.gone === true || String(s.state || "").toLowerCase() === "hidden" || String(s.state || "").toLowerCase() === "detached";
    const explicitGone = typeof s.gone === "string" ? s.gone : "";
    const wantTextGone = s.textGone !== undefined ? String(s.textGone) : "";
    const wantSelGone = s.selectorGone !== undefined ? String(s.selectorGone) : "";
    const rawCaptchaClear = s.captchaClear !== undefined ? s.captchaClear : s.captcha_clear;
    const captchaClearNorm = String(rawCaptchaClear || "").toLowerCase();
    const wantCaptchaClear = rawCaptchaClear === true || captchaClearNorm === "true" || captchaClearNorm === "clear";
    const rawCaptchaHandoff = s.captchaHandoff !== undefined ? s.captchaHandoff : s.captcha_handoff;
    const autoCaptchaHandoff = !s.required && (rawCaptchaHandoff === undefined || rawCaptchaHandoff === null
      ? Boolean(defaultCaptchaHandoff)
      : !(rawCaptchaHandoff === false || ["false", "0", "no", "off"].includes(String(rawCaptchaHandoff).toLowerCase())));
    const rawCaptchaHandoffTimeout = s.captchaHandoffTimeoutMs ?? s.captcha_handoff_timeout_ms;
    const captchaHandoffTimeoutNum = Number(rawCaptchaHandoffTimeout ?? 120000);
    const captchaHandoffTimeoutMs = Math.max(0, Math.min(Number.isFinite(captchaHandoffTimeoutNum) ? captchaHandoffTimeoutNum : 120000, 120000));
    const rawCaptchaSolve = s.captchaSolve !== undefined ? s.captchaSolve : s.captcha_solve;
    const captchaSolveEnabled = rawCaptchaSolve === undefined || rawCaptchaSolve === null
      ? Boolean(defaultCaptchaHandoff)
      : !(rawCaptchaSolve === false || ["false", "0", "no", "off"].includes(String(rawCaptchaSolve).toLowerCase()));
    const rawSolveGrace = s.captchaSolveGraceMs ?? s.captcha_solve_grace_ms;
    const solveGraceNum = Number(rawSolveGrace ?? 8000);
    const captchaSolveGraceMs = Math.max(1000, Math.min(Number.isFinite(solveGraceNum) ? solveGraceNum : 8000, 60000));
    const rawSolverDone = s.captchaSolverDone !== undefined ? s.captchaSolverDone : s.captcha_solver_done;
    const captchaSolverDone = rawSolverDone === true || ["true", "1", "yes", "on"].includes(String(rawSolverDone || "").toLowerCase());

    let textList = [];
    if (Array.isArray(s.anyText)) {
      textList = s.anyText.map(x => String(x)).filter(Boolean);
    } else if (Array.isArray(s.text)) {
      textList = s.text.map(x => String(x)).filter(Boolean);
    } else if (s.text !== undefined && s.text !== null && String(s.text) !== "") {
      textList = [String(s.text)];
    }

    const fallbackTarget = (!wantUrl && !wantSel && !wantJs && !wantChangeJs && !explicitGone && !wantTextGone && !wantSelGone && !wantCaptchaClear && textList.length === 0)
      ? String(s.target || s.uid || s.ref || s.name || s.value || "").trim()
      : "";

    const descParts = [];
    if (textList.length > 0) descParts.push(`${invertFlag ? "text gone" : "text"}=${JSON.stringify(textList.length === 1 ? textList[0] : textList)}`);
    if (wantSel) descParts.push(`${invertFlag ? "selector gone" : "selector"}=${JSON.stringify(wantSel)}`);
    if (wantUrl) descParts.push(`url=${JSON.stringify(wantUrl)}`);
    if (explicitGone) descParts.push(`gone=${JSON.stringify(explicitGone)}`);
    if (wantTextGone) descParts.push(`textGone=${JSON.stringify(wantTextGone)}`);
    if (wantSelGone) descParts.push(`selectorGone=${JSON.stringify(wantSelGone)}`);
    if (wantCaptchaClear) descParts.push("captcha clear");
    if (wantJs) descParts.push("js condition");
    if (wantChangeJs) descParts.push("js change");
    if (fallbackTarget) descParts.push(JSON.stringify(fallbackTarget));
    const desc = descParts.join(", ") || "condition";

    const t0 = performance.now();
    let waitDeadline = t0 + timeoutMs;
    if (s.required) {
      if (!Number.isFinite(timeoutMs)) throw new Error("invalid waitFor timeout");
      if (!descParts.length) throw new Error("required waitFor needs a condition");
      if (wantJs) {
        const expr = wantJs.trim().replace(/;+$/, "");
        wantJs = `(${sampleCondition})(async () => (
${expr}
), ${JSON.stringify(store.waitDocument)}, ${waitDeadline}, ${!!s.readValue})`;
      }
    }

    if ((wantJs || wantChangeJs) && store.strictCsp) {
      return {
        ok: false,
        waitEvalCsp: true,
        code: wantChangeJs || wantJs,
        change: Boolean(wantChangeJs),
        timeoutMs,
        intervalMs: customIntervalMs || 250,
        desc
      };
    }

    const looksLikeCss = (str) => /^[#.@\[]|[>+~]/.test(str);
    let changeBaseline = null;
    let changeHasBaseline = false;
    let lastEvalOutput = undefined;
    let lastEvalRaw = undefined;
    let cspEscalation = null;

    const checkOnce = async () => {
      if (wantCaptchaClear) {
        const capNow = inspectCaptchaChallenge();
        if (capNow.detected && !capNow.solved) return false;
      }
      if (wantUrl) {
        const href = String(location.href || "");
        const reUrl = parseRegexLiteral(wantUrl);
        if (reUrl) {
          if (!reUrl.test(href)) return false;
        } else if (!href.toLowerCase().includes(wantUrl.toLowerCase())) {
          return false;
        }
      }
      let pageTxtRaw = null;
      let pageTxtLower = null;
      let pageTxtFolded = null;
      const getPageTexts = () => {
        if (pageTxtRaw === null) {
          pageTxtRaw = getVisiblePageText();
          pageTxtLower = pageTxtRaw.toLowerCase();
          pageTxtFolded = foldCjk(pageTxtLower);
        }
        return { raw: pageTxtRaw, lower: pageTxtLower, folded: pageTxtFolded };
      };
      if (textList.length > 0) {
        const pt = getPageTexts();
        const matchedAny = textList.some(t => {
          if (matchTextPattern(t, pt.raw, pt.lower, pt.folded)) return true;
          if (parseRegexLiteral(t)) return false;
          const el = resolveEl(t);
          return Boolean(el && isVisible(el));
        });
        if (invertFlag ? matchedAny : !matchedAny) return false;
      }
      if (wantSel) {
        const matchedSel = matchSingleSelectorOrUid(wantSel, requireVisible);
        if (invertFlag ? matchedSel : !matchedSel) return false;
      }
      if (explicitGone) {
        const pt = getPageTexts();
        const present = looksLikeCss(explicitGone)
          ? matchSingleSelectorOrUid(explicitGone, true)
          : (matchTextPattern(explicitGone, pt.raw, pt.lower, pt.folded) || (!parseRegexLiteral(explicitGone) && Boolean(resolveEl(explicitGone))));
        if (present) return false;
      }
      if (wantTextGone) {
        const pt = getPageTexts();
        if (matchTextPattern(wantTextGone, pt.raw, pt.lower, pt.folded)) return false;
      }
      if (wantSelGone) {
        if (matchSingleSelectorOrUid(wantSelGone, true)) return false;
      }
      if (fallbackTarget) {
        const pt = getPageTexts();
        const isRe = Boolean(parseRegexLiteral(fallbackTarget));
        const matchedFb = looksLikeCss(fallbackTarget)
          ? (matchSingleSelectorOrUid(fallbackTarget, requireVisible) || matchTextPattern(fallbackTarget, pt.raw, pt.lower, pt.folded))
          : (matchTextPattern(fallbackTarget, pt.raw, pt.lower, pt.folded) || (!isRe && matchSingleSelectorOrUid(fallbackTarget, requireVisible)));
        if (invertFlag ? matchedFb : !matchedFb) return false;
      }
      if (wantJs) {
        try {
          const jsRes = await runInPageEval(wantJs);
          if (!jsRes) return false;
          if (typeof jsRes !== "boolean") {
            lastEvalOutput = safeStringifyEval(jsRes);
            lastEvalRaw = toCloneableEval(jsRes);
          }
        } catch (err) {
          if (err instanceof CspCompileError) {
            store.strictCsp = true;
            cspEscalation = { code: wantJs, change: false };
            return false;
          }
          return false;
        }
      }
      if (wantChangeJs) {
        try {
          const curVal = await runInPageEval(wantChangeJs);
          const curStr = curVal === undefined ? "" : safeStringifyEval(curVal);
          if (!changeHasBaseline) {
            changeBaseline = curStr;
            changeHasBaseline = true;
            return false;
          }
          if (curStr === changeBaseline) return false;
          lastEvalOutput = curStr;
          lastEvalRaw = toCloneableEval(curVal);
        } catch (err) {
          if (err instanceof CspCompileError) {
            store.strictCsp = true;
            cspEscalation = { code: wantChangeJs, change: true };
            return false;
          }
          return false;
        }
      }
      // A long task may unblock a selector or text match after its timer expired.
      return !s.required || !!lastEvalRaw?.waitError || performance.now() < waitDeadline;
    };

    const rawFailOn = s.failOn !== undefined ? s.failOn : s.abortOn;
    let failOnList = [];
    if (Array.isArray(rawFailOn)) {
      failOnList = rawFailOn.map(x => String(x)).filter(Boolean);
    } else if (rawFailOn !== undefined && rawFailOn !== null && String(rawFailOn) !== "") {
      failOnList = [String(rawFailOn)];
    }

    const checkFailOn = () => {
      if (failOnList.length === 0) return "";
      const hrefRaw = String(location.href || "");
      const hrefLower = hrefRaw.toLowerCase();
      const pageRaw = getVisiblePageText();
      const pageLower = pageRaw.toLowerCase();
      const pageFolded = foldCjk(pageLower);
      for (const pat of failOnList) {
        const re = parseRegexLiteral(pat);
        if (re) {
          if (re.test(hrefRaw) || re.test(pageRaw) || re.test(pageFolded)) return pat;
        } else {
          const pl = pat.toLowerCase();
          if (hrefLower.includes(pl) || matchTextPattern(pat, pageRaw, pageLower, pageFolded)) return pat;
        }
      }
      return "";
    };

    let captchaHandoffActive = false;
    let captchaHandoffDeadline = 0;
    let captchaHandoffStartedAt = 0;
    const captchaBlocks = (cap) => Boolean(cap && cap.detected && cap.humanRequired);
    const beginCaptchaHandoff = () => {
      if (!autoCaptchaHandoff) return false;
      if (captchaHandoffActive) return true;
      captchaHandoffActive = true;
      captchaHandoffStartedAt = performance.now();
      captchaHandoffDeadline = performance.now() + captchaHandoffTimeoutMs;
      return true;
    };
    const updateCaptchaHandoff = () => {
      if (!captchaHandoffActive) return;
      const capNow = inspectCaptchaChallenge();
      if (!captchaBlocks(capNow)) {
        captchaHandoffActive = false;
        captchaHandoffStartedAt = 0;
        store.captchaClicks = 0;
        store.captchaLastClickAt = 0;
        waitDeadline = performance.now() + timeoutMs;
      }
    };
    const tryCaptchaClickTarget = (capNow) => {
      if (!captchaSolveEnabled || !canCaptchaClick || !captchaBlocks(capNow)) return null;
      const clicks = Number(store.captchaClicks || 0);
      const sinceClick = performance.now() - Number(store.captchaLastClickAt || -1e9);
      if (clicks >= 2 || (clicks >= 1 && sinceClick < 10000)) return null;
      return captchaClickTarget(capNow);
    };
    const solverEscalationDue = () => Boolean(
      captchaHandoffActive
      && captchaSolveEnabled
      && captchaSolverAvailable
      && !captchaSolverDone
      && captchaHandoffStartedAt > 0
      && performance.now() - captchaHandoffStartedAt >= captchaSolveGraceMs
    );
    const activeWaitDeadline = () => captchaHandoffActive ? captchaHandoffDeadline : waitDeadline;
    const descLower = desc.toLowerCase();
    if (await checkOnce()) {
      store.captchaClicks = 0;
      return { ok: true, elapsedMs: +(performance.now() - t0).toFixed(2), evalOutput: lastEvalOutput, evalRaw: lastEvalRaw };
    }
    if (cspEscalation) {
      return {
        ok: false,
        waitEvalCsp: true,
        code: cspEscalation.code,
        change: cspEscalation.change,
        timeoutMs,
        intervalMs: customIntervalMs || 250,
        desc
      };
    }
    const initialFail = checkFailOn();
    if (initialFail) {
      return { ok: false, failOnMatched: initialFail, elapsedMs: +(performance.now() - t0).toFixed(2), desc, contextHint: summarizeWaitTimeoutContext() };
    }
    const initialChallenge = detectBotChallenge(descLower, autoCaptchaHandoff);
    if (initialChallenge) {
      const capNow = inspectCaptchaChallenge();
      const clickTarget = tryCaptchaClickTarget(capNow);
      if (clickTarget) {
        store.captchaClicks = Number(store.captchaClicks || 0) + 1;
        store.captchaLastClickAt = performance.now();
        return { captchaClick: clickTarget, captcha: capNow.detected ? capNow : null, elapsedMs: +(performance.now() - t0).toFixed(2), desc };
      }
      if (!beginCaptchaHandoff()) {
        return { ok: false, botChallenge: initialChallenge, captcha: capNow.detected ? capNow : null, elapsedMs: +(performance.now() - t0).toFixed(2), desc };
      }
    }
    let pollMs = customIntervalMs || 50;
    let lastCheckAt = performance.now();
    while (performance.now() < activeWaitDeadline()) {
      if (store.navigating) return { navigating: true };
      const rem = Math.max(1, activeWaitDeadline() - performance.now());
      let wokenByMutation = false;
      await new Promise(resolve => {
        let done = false;
        const finish = (fromMut) => {
          if (done) return;
          done = true;
          wokenByMutation = Boolean(fromMut);
          waiters.delete(onMut);
          clearTimeout(tid);
          resolve();
        };
        const onMut = () => finish(true);
        const tid = setTimeout(() => finish(false), Math.min(pollMs, rem));
        if (!customIntervalMs) waiters.add(onMut);
      });
      if (store.navigating) return { navigating: true };
      if (wokenByMutation) {
        pollMs = 50;
        const sinceLast = performance.now() - lastCheckAt;
        const minInterval = s.required ? 16 : 60;
        if (sinceLast < minInterval) {
          const waitRem = Math.min(minInterval - sinceLast, Math.max(0, timeoutMs - (performance.now() - t0)));
          if (waitRem > 0) await new Promise(r => setTimeout(r, waitRem));
          if (store.navigating) return { navigating: true };
        }
      } else if (!customIntervalMs) {
        pollMs = Math.min(250, Math.round(pollMs * 1.6));
      }
      lastCheckAt = performance.now();
      if (await checkOnce()) {
        store.captchaClicks = 0;
        return { ok: true, elapsedMs: +(performance.now() - t0).toFixed(2), evalOutput: lastEvalOutput, evalRaw: lastEvalRaw };
      }
      if (cspEscalation) {
        return {
          ok: false,
          waitEvalCsp: true,
          code: cspEscalation.code,
          change: cspEscalation.change,
          timeoutMs: Math.max(200, timeoutMs - Math.round(performance.now() - t0)),
          intervalMs: customIntervalMs || 250,
          desc
        };
      }
      updateCaptchaHandoff();
      if (solverEscalationDue()) {
        const capDue = inspectCaptchaChallenge();
        if (captchaBlocks(capDue)) {
          return { ok: false, captchaSolverNeeded: capDue, captcha: capDue, elapsedMs: +(performance.now() - t0).toFixed(2), desc };
        }
      }
      const midFail = checkFailOn();
      if (midFail) {
        return { ok: false, failOnMatched: midFail, elapsedMs: +(performance.now() - t0).toFixed(2), desc, contextHint: summarizeWaitTimeoutContext() };
      }
      const elapsedNow = +(performance.now() - t0).toFixed(2);
      const midChallenge = detectBotChallenge(descLower, autoCaptchaHandoff);
      if (midChallenge) {
        const capNow = inspectCaptchaChallenge();
        const clickTarget = tryCaptchaClickTarget(capNow);
        if (clickTarget) {
          store.captchaClicks = Number(store.captchaClicks || 0) + 1;
          store.captchaLastClickAt = performance.now();
          return { captchaClick: clickTarget, captcha: capNow.detected ? capNow : null, elapsedMs: elapsedNow, desc };
        }
        if (!beginCaptchaHandoff()) {
          return { ok: false, botChallenge: midChallenge, captcha: capNow.detected ? capNow : null, elapsedMs: elapsedNow, desc };
        }
      }
      const loginRedir = detectLoginRedirect(descLower, elapsedNow, intendedUrl);
      if (loginRedir) {
        return { ok: false, loginRedirect: loginRedir, elapsedMs: elapsedNow, desc, contextHint: summarizeWaitTimeoutContext() };
      }
      const termErr = detectTerminalErrorPage(descLower, elapsedNow);
      if (termErr) {
        return { ok: false, terminalError: termErr, elapsedMs: elapsedNow, desc, contextHint: summarizeWaitTimeoutContext() };
      }
    }
    const endCaptcha = inspectCaptchaChallenge();
    return {
      ok: false,
      timedOut: true,
      timeoutMs,
      elapsedMs: +(performance.now() - t0).toFixed(2),
      desc,
      contextHint: summarizeWaitTimeoutContext(),
      botChallenge: endCaptcha.detected && endCaptcha.humanRequired ? endCaptcha.kind : undefined,
      captcha: endCaptcha.detected ? endCaptcha : null
    };
  }

  function interpolateTemplate(val, args) {
    if (typeof val === "string") {
      const exactMatch = val.match(/^(?:\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}|\$([a-zA-Z0-9_]+))$/);
      if (exactMatch) {
        const key = exactMatch[1] || exactMatch[2];
        if (args && Object.prototype.hasOwnProperty.call(args, key)) {
          return args[key];
        }
      }
      return val
        .replace(/\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}/g, (_, k) => (args && args[k] !== undefined ? String(args[k]) : `{{${k}}}`))
        .replace(/\$([a-zA-Z0-9_]+)/g, (m, k) => (args && args[k] !== undefined ? String(args[k]) : m));
    }
    if (Array.isArray(val)) {
      return val.map(v => interpolateTemplate(v, args));
    }
    if (val && typeof val === "object") {
      const out = {};
      for (const [k, v] of Object.entries(val)) {
        out[k] = interpolateTemplate(v, args);
      }
      return out;
    }
    return val;
  }

  function getWebMcpContext() {
    if (typeof document !== "undefined" && document && document.modelContext) {
      return document.modelContext;
    }
    if (typeof navigator !== "undefined" && navigator && navigator.modelContext) {
      return navigator.modelContext;
    }
    return null;
  }

  function getWebMcpTestingContext() {
    if (typeof navigator !== "undefined" && navigator && navigator.modelContextTesting) {
      return navigator.modelContextTesting;
    }
    return null;
  }

  const formProto = typeof HTMLFormElement !== "undefined" ? HTMLFormElement.prototype : null;
  const formElementsGetter = formProto ? Object.getOwnPropertyDescriptor(formProto, "elements")?.get : null;
  const formNoValidateGetter = formProto ? Object.getOwnPropertyDescriptor(formProto, "noValidate")?.get : null;
  const formCheckValidity = formProto?.checkValidity || null;
  const formRequestSubmit = formProto?.requestSubmit || null;
  const formSubmit = formProto?.submit || null;

  function formControls(form) {
    const list = formElementsGetter
      ? formElementsGetter.call(form)
      : form.querySelectorAll("input[name], select[name], textarea[name]");
    return Array.from(list || []);
  }

  function isFormNoValidate(form) {
    return formNoValidateGetter ? Boolean(formNoValidateGetter.call(form)) : Boolean(form.noValidate);
  }

  function isSubmitterNoValidate(submitter) {
    if (!submitter) return false;
    const proto = submitter.constructor?.prototype;
    const getter = proto ? Object.getOwnPropertyDescriptor(proto, "formNoValidate")?.get : null;
    if (getter) return Boolean(getter.call(submitter));
    return Element.prototype.hasAttribute.call(submitter, "formnovalidate");
  }

  function checkFormValidity(form) {
    return formCheckValidity ? formCheckValidity.call(form) : form.checkValidity();
  }

  function submitFormElement(form, submitter) {
    if (formRequestSubmit) {
      if (submitter) formRequestSubmit.call(form, submitter);
      else formRequestSubmit.call(form);
      return true;
    }
    if (formSubmit) {
      formSubmit.call(form);
      return true;
    }
    if (typeof form.requestSubmit === "function") {
      if (submitter) form.requestSubmit(submitter);
      else form.requestSubmit();
      return true;
    }
    if (typeof form.submit === "function") {
      form.submit();
      return true;
    }
    return false;
  }

  function collectDeclarativeWebMcpForms() {
    if (typeof document === "undefined" || !document || typeof document.querySelectorAll !== "function") {
      return [];
    }
    const forms = Array.from(document.querySelectorAll("form[toolname]"));
    const out = [];
    for (const form of forms) {
      const name = String(form.getAttribute("toolname") || "").trim();
      if (!name || !form.isConnected) continue;
      const description = String(form.getAttribute("tooldescription") || "").trim();
      const autoSubmit = form.hasAttribute("toolautosubmit");
      const properties = {};
      const required = [];
      const controls = formControls(form);
      for (const ctrl of controls) {
        if (!["input", "select", "textarea"].includes(tagOf(ctrl)) || ctrl.form !== form) continue;
        const fieldName = String(ctrl.getAttribute("name") || "").trim();
        if (!fieldName) continue;
        const fType = String(ctrl.getAttribute("type") || ctrl.tagName || "text").toLowerCase();
        if (fType === "submit" || fType === "button" || fType === "reset") continue;
        const prop = {
          type: fType === "checkbox" ? "boolean" : (fType === "number" || fType === "range" ? "number" : "string")
        };
        const pDesc = String(
          ctrl.getAttribute("toolparamdescription")
          || ctrl.getAttribute("toolparamtitle")
          || ctrl.getAttribute("aria-label")
          || ctrl.getAttribute("placeholder")
          || ""
        ).trim();
        if (pDesc) prop.description = pDesc;
        if (ctrl.tagName === "SELECT") {
          const vals = Array.from(ctrl.options || []).map(o => o.value).filter(Boolean);
          if (vals.length) prop.enum = vals;
        }
        properties[fieldName] = prop;
        if (ctrl.required && !required.includes(fieldName)) required.push(fieldName);
      }
      out.push({
        name,
        description,
        autoSubmit,
        source: "declarative",
        inputSchema: { type: "object", properties, ...(required.length ? { required } : {}) },
        form
      });
    }
    return out;
  }

  function readSyncModelContextTools(ctx) {
    if (!ctx) return [];
    if (Array.isArray(ctx.tools)) return ctx.tools;
    try {
      if (typeof ctx.listTools === "function") {
        const res = ctx.listTools();
        if (Array.isArray(res)) return res;
      }
    } catch (_) {}
    try {
      if (typeof ctx.getTools === "function") {
        const res = ctx.getTools();
        if (Array.isArray(res)) return res;
      }
    } catch (_) {}
    return [];
  }

  const webMcpInvocations = new Map();
  let webMcpInvSeq = 0;
  let lastWebMcpCatalogHash = "";

  function listWebMcpTools() {
    const out = [];
    const unverifiedTools = [];
    const seen = new Set();
    const topOrigin = String(window.location && window.location.origin || "");
    const frameId = window === window.top ? "main" : `child:${String(window.name || "frame")}`;
    const pushTool = (t, source, claimedOrigin = topOrigin) => {
      if (!t || !t.name) return;
      const name = String(t.name);
      if (seen.has(name)) return;
      seen.add(name);
      const origin = String(t.origin || claimedOrigin || topOrigin);
      const verified = !origin || !topOrigin || origin === topOrigin;
      const entry = {
        name,
        source,
        origin,
        frameId: String(t.frameId || frameId),
        untrusted: true,
        verified
      };
      if (t.description) entry.description = String(t.description).slice(0, 512);
      if (t.inputSchema) entry.inputSchema = t.inputSchema;
      if (source === "declarative") entry.autoSubmit = Boolean(t.autoSubmit);
      if (verified) {
        out.push(entry);
      } else {
        unverifiedTools.push(entry);
      }
    };
    const testCtx = getWebMcpTestingContext();
    if (testCtx && typeof testCtx.listTools === "function") {
      try {
        const listed = testCtx.listTools();
        if (Array.isArray(listed)) {
          for (const t of listed) pushTool(t, "modelContextTesting", topOrigin);
        }
      } catch (_) {}
    }
    const ctx = getWebMcpContext();
    for (const t of readSyncModelContextTools(ctx)) {
      pushTool(t, document && document.modelContext === ctx ? "document.modelContext" : "navigator.modelContext", topOrigin);
    }
    for (const d of collectDeclarativeWebMcpForms()) {
      pushTool(d, "declarative", topOrigin);
    }
    for (const [name, vt] of virtualTools.entries()) {
      pushTool({ name, description: vt && vt.description ? vt.description : "" }, "virtual", topOrigin);
    }
    out.unverifiedTools = unverifiedTools;
    return out;
  }

  // [3.2] Byte-bounded proactive WebMCP catalog (<=4KB, full descriptions when <=4 tools,
  // shortened when >4, re-advertised only on delta/navigation, marked untrusted).
  function buildWebMcpCatalog(maxBytes = 4096, force = false) {
    const tools = listWebMcpTools();
    const unverified = Array.isArray(tools.unverifiedTools) ? tools.unverifiedTools : [];
    const compact = tools.length > 4;
    const rows = [];
    let used = 0;
    for (const t of tools) {
      const rec = compact
        ? { name: t.name, desc: String(t.description || "").slice(0, 80), untrusted: true }
        : { name: t.name, desc: String(t.description || "").slice(0, 240), schema: t.inputSchema || null, untrusted: true };
      const enc = JSON.stringify(rec);
      if (used + enc.length > maxBytes) break;
      rows.push(rec);
      used += enc.length;
    }
    const loc = window.location || {};
    const hash = crc32(String(loc.origin || "") + String(loc.pathname || "") + JSON.stringify(rows));
    const changed = force || hash !== lastWebMcpCatalogHash;
    if (changed) lastWebMcpCatalogHash = hash;
    return {
      changed,
      hash,
      count: tools.length,
      unverifiedCount: unverified.length,
      untrusted: true,
      tools: rows
    };
  }

  function cancelWebMcpInvocation(invocationId) {
    const rec = webMcpInvocations.get(String(invocationId || ""));
    if (!rec) return { ok: false, error: "invocation not found" };
    if (rec.state === "pending") {
      rec.state = "canceled";
      rec.finishedAt = Date.now();
    }
    return { ok: true, invocation: rec };
  }

  function listWebMcpInvocations() {
    return Array.from(webMcpInvocations.values()).slice(-32);
  }

  class FormValidationError extends Error {}

  function checkWrites(writes) {
    for (const check of writes.values()) check();
  }

  function validateSubmission(form, submitter, writes) {
    checkWrites(writes);
    if (submitter && (!submitter.isConnected || submitter.matches(':disabled,[aria-disabled="true"]'))) {
      throw new FormValidationError("Submit control is disabled");
    }
    if (!isFormNoValidate(form) && !isSubmitterNoValidate(submitter) && !checkFormValidity(form)) {
      throw new FormValidationError("Form failed native validation");
    }
    writes.clear();
  }

  async function invokeDeclarativeWebMcpForm(decl, args, writes, formTarget) {
    const form = decl.form;
    const payload = (args && typeof args === "object") ? args : {};
    const fieldsFilled = [];
    const missing = new Set(Object.keys(payload).filter(key => key !== "__submit"));
    const controls = formControls(form);
    for (const ctrl of controls) {
      if (!["input", "select", "textarea"].includes(tagOf(ctrl)) || ctrl.form !== form) continue;
      const fieldName = String(ctrl.getAttribute("name") || "").trim();
      if (!fieldName || !(fieldName in payload)) continue;
      checkFormTarget(formTarget);
      const val = payload[fieldName];
      const radio = ctrl.type === "radio";
      if (radio && String(ctrl.value) !== String(val)) continue;
      const value = String(val ?? "");
      const checked = !["", "false", "0", "off", "no", "unchecked"].includes(value.trim().toLowerCase());
      await setNativeValue(ctrl, radio || (ctrl.type === "checkbox" ? checked : value), false, writes, undefined, formTarget);
      fieldsFilled.push([ctrl, fieldName]);
      missing.delete(fieldName);
    }
    if (missing.size) throw new Error(`Unavailable form field or choice: ${[...missing].join(", ")}`);
    // A later input or change listener can invalidate an earlier field.
    if (writes.size) await new Promise(resolve => setTimeout(resolve, 0));
    for (const [ctrl, name] of fieldsFilled) {
      if (ctrl.name.trim() !== name) throw new Error("Form field changed");
    }
    const shouldSubmit = payload.__submit !== false;
    let submitted = false;
    if (shouldSubmit) {
      checkFormTarget(formTarget);
      validateSubmission(form, undefined, writes);
      submitted = submitFormElement(form, undefined);
    } else {
      checkWrites(writes);
    }
    return {
      ok: true,
      declarative: true,
      tool: decl.name,
      fieldsFilled: fieldsFilled.map(([, name]) => name),
      submitted
    };
  }

  async function invokeWebMcp(toolName, args, formTarget, writes = new Map()) {
    const targetName = String(toolName);
    const callArgs = args || {};
    const invId = `wmcp_${++webMcpInvSeq}`;
    const startLoc = window.location || {};
    const startOrigin = String(startLoc.origin || "");
    const startDoc = document;
    const startWaitDoc = store.waitDocument;
    let pageUnloaded = false;
    const onUnload = () => { pageUnloaded = true; };
    if (typeof window.addEventListener === "function") {
      window.addEventListener("pagehide", onUnload);
    }
    const invRec = {
      id: invId,
      tool: targetName,
      state: "pending",
      origin: startOrigin,
      startedAt: Date.now(),
      finishedAt: null,
      untrusted: true
    };
    webMcpInvocations.set(invId, invRec);
    const finishInv = (val) => {
      if (typeof window.removeEventListener === "function") {
        window.removeEventListener("pagehide", onUnload);
      }
      if (invRec.state === "canceled") {
        throw new Error(`WebMCP invocation '${invId}' was canceled`);
      }
      const curLoc = window.location || {};
      const curOrigin = String(curLoc.origin || "");
      const docChanged = pageUnloaded || document !== startDoc || store.waitDocument !== startWaitDoc || (startOrigin && curOrigin && curOrigin !== startOrigin);
      if (docChanged) {
        invRec.state = "webmcp_context_changed";
        invRec.finishedAt = Date.now();
        throw new Error("ERR_CONTEXT_CHANGED: page navigated during WebMCP invocation");
      }
      invRec.state = "completed";
      invRec.finishedAt = Date.now();
      return val;
    };
    const testCtx = getWebMcpTestingContext();
    if (testCtx && typeof testCtx.executeTool === "function") {
      let testHas = false;
      if (typeof testCtx.listTools === "function") {
        try {
          const listed = await testCtx.listTools();
          if (Array.isArray(listed)) {
            testHas = listed.some(t => t && String(t.name) === targetName);
          }
        } catch (_) {}
      }
      if (testHas) {
        const rawRes = await testCtx.executeTool(targetName, JSON.stringify(callArgs));
        if (typeof rawRes === "string") {
          try { return finishInv(JSON.parse(rawRes)); } catch (_) { return finishInv(rawRes); }
        }
        return finishInv(rawRes);
      }
    }
    const ctx = getWebMcpContext();
    if (ctx) {
      let tools = readSyncModelContextTools(ctx);
      if (tools.length === 0 && typeof ctx.listTools === "function") {
        try {
          const listed = await ctx.listTools();
          if (Array.isArray(listed)) tools = listed;
        } catch (_) {}
      }
      const found = tools.find(t => t && String(t.name) === targetName);
      if (found && typeof found.execute === "function") {
        return finishInv(await found.execute(callArgs));
      }
      const callFn = typeof ctx.callTool === "function"
        ? ctx.callTool.bind(ctx)
        : (typeof ctx.executeTool === "function" ? ctx.executeTool.bind(ctx) : null);
      if (callFn && (!virtualTools.has(targetName) || found)) {
        try {
          return finishInv(await callFn(targetName, callArgs));
        } catch (err) {
          if (!virtualTools.has(targetName)) { invRec.state = "failed"; invRec.finishedAt = Date.now(); throw err; }
        }
      }
    }
    const decl = collectDeclarativeWebMcpForms().find(d => d.name === targetName);
    if (decl) {
      return finishInv(await invokeDeclarativeWebMcpForm(decl, callArgs, writes, formTarget));
    }
    const vTool = virtualTools.get(targetName);
    if (vTool) {
      const interpolatedSteps = interpolateTemplate(vTool.steps, callArgs);
      const subRes = await executeBatch({
        agent: "macro",
        virtualMacro: true,
        formTarget,
        steps: interpolatedSteps,
        skipSnapshot: true,
        settle: true
      }, writes);
      if (subRes.errors && subRes.errors.length > 0) {
        invRec.state = "failed";
        invRec.finishedAt = Date.now();
        throw new Error(`Virtual WebMCP macro '${targetName}' failed: ${subRes.errors.join("; ")}`);
      }
      return finishInv({
        ok: true,
        macro: targetName,
        stepsExecuted: interpolatedSteps.length,
        outputs: subRes.evalOutputs || []
      });
    }
    invRec.state = "failed";
    invRec.finishedAt = Date.now();
    if (!ctx && !testCtx) {
      throw new Error("WebMCP (document.modelContext / navigator.modelContext / form[toolname]) not available on page and no virtual macro registered");
    }
    throw new Error(`WebMCP tool not found or not executable: ${targetName}`);
  }

  function updateAgentCursor(st, el, op, explicitX, explicitY) {
    if (typeof explicitX === "number" && typeof explicitY === "number") {
      st.cursor = {
        agent: st.agent,
        x: Math.round(explicitX),
        y: Math.round(explicitY),
        uid: el ? getUid(el) : "@xy",
        label: el ? getLabel(el) : "",
        op
      };
      return;
    }
    if (el) {
      const rect = getEffectiveRect(el);
      const uid = getUid(el);
      const label = getLabel(el);
      uidToMeta.set(uid, { role: getRole(el), label });
      st.cursor = {
        agent: st.agent,
        x: Math.round(rect.left + rect.width / 2),
        y: Math.round(rect.top + rect.height / 2),
        uid,
        label,
        op
      };
    }
  }

  function uploadDialog(el) {
    for (let node = el; node; node = node.getRootNode().host) {
      const dialog = node.closest("[role='dialog'], [aria-modal='true'], dialog");
      if (dialog) return dialog;
    }
    return null;
  }

  async function captureUploadInput(trigger, dialog) {
    const proto = HTMLInputElement.prototype;
    const original = proto.click;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "click");
    const clicked = new Set();
    const before = new Set(queryAllDeep("input[type='file']"));
    proto.click = function(...args) {
      if (this.type !== "file") return original.apply(this, args);
      if (!this.isConnected || uploadDialog(this) === dialog) clicked.add(this);
    };
    try {
      trigger.click();
      if (!clicked.size) await new Promise(resolve => setTimeout(resolve, 0));
    } finally {
      if (descriptor) Object.defineProperty(proto, "click", descriptor);
      else delete proto.click;
    }
    const candidates = clicked.size ? [...clicked] : Array.from(queryAllDeep("input[type='file']"))
      .filter(input => !before.has(input) && uploadDialog(input) === dialog);
    if (candidates.length !== 1) return null;
    const input = candidates[0];
    if (!input.isConnected) {
      // Keep the original element and its page listeners reachable by Playwright and MV3.
      const mount = document.createElement("div");
      mount.hidden = true;
      mount.setAttribute("data-fmu-upload-mount", "");
      mount.append(input);
      (dialog && dialog.isConnected ? dialog : document.body).append(mount);
      input.addEventListener("change", () => mount.remove(), { once: true, capture: true });
    }
    return input;
  }

  const VALID_WEB_OPS = new Set([
    "click", "upload", "fill", "set", "type", "select", "move",
    "press", "key", "wait", "sleep", "delay", "settle",
    "waitfor", "wait_for", "waituntil", "waitforcaptchaclear", "wait_for_captcha_clear",
    "captchastatus", "captcha_status", "detectcaptcha", "detect_captcha",
    "solvecaptcha", "solve_captcha", "captchasolve", "captchatiles", "captcha_tiles",
    "text", "readtext", "readmain",
    "eval", "evaluate", "webmcp", "calltool",
    "goto", "navigate", "open", "close", "snapshot", "diff", "ocr",
    "screenshot", "viewport", "setviewport", "resetviewport", "errors", "clearerrors"
  ]);

  const NON_EXPR_STMT_RE = /^(?:const|let|var|if|for|while|do|switch|try|throw|return|break|continue|function|class|debugger)\b/;

  function scanJsTopLevel(rawCode) {
    const src = String(rawCode || "").trim();
    const n = src.length;
    let inStr = null;
    let inLineComment = false;
    let inBlockComment = false;
    let escape = false;
    let depth = 0;
    let hasTopReturn = false;
    const semiPositions = [];

    for (let i = 0; i < n; i++) {
      const ch = src[i];
      const nxt = i + 1 < n ? src[i + 1] : "";
      if (inLineComment) {
        if (ch === "\n") inLineComment = false;
        continue;
      }
      if (inBlockComment) {
        if (ch === "*" && nxt === "/") {
          inBlockComment = false;
          i++;
        }
        continue;
      }
      if (escape) {
        escape = false;
        continue;
      }
      if (inStr !== null) {
        if (ch === "\\") escape = true;
        else if (ch === inStr) inStr = null;
        continue;
      }
      if (ch === "/" && nxt === "/") {
        inLineComment = true;
        i++;
        continue;
      }
      if (ch === "/" && nxt === "*") {
        inBlockComment = true;
        i++;
        continue;
      }
      if (ch === "'" || ch === '"' || ch === "`") {
        inStr = ch;
        continue;
      }
      if (ch === "(" || ch === "[" || ch === "{") {
        depth++;
        continue;
      }
      if (ch === ")" || ch === "]" || ch === "}") {
        depth = Math.max(0, depth - 1);
        continue;
      }
      if (depth === 0) {
        if (ch === ";") {
          semiPositions.push(i);
        } else if (
          ch === "r"
          && src.slice(i, i + 6) === "return"
          && (i === 0 || !/[a-zA-Z0-9_$.]/.test(src[i - 1]))
          && (i + 6 >= n || !/[a-zA-Z0-9_$]/.test(src[i + 6]))
        ) {
          hasTopReturn = true;
        }
      }
    }

    let trimmed = src;
    while (trimmed.endsWith(";")) {
      trimmed = trimmed.slice(0, -1).trimEnd();
    }
    let lastSemi = -1;
    for (let i = 0; i < semiPositions.length; i++) {
      const pos = semiPositions[i];
      if (pos < trimmed.length && trimmed.slice(pos + 1).trim().length > 0) {
        lastSemi = pos;
      }
    }
    const tailStmt = lastSemi >= 0 ? trimmed.slice(lastSemi + 1).trim() : trimmed;
    let tailHasAssign = false;
    if (tailStmt) {
      let tStr = null;
      let tEsc = false;
      let tDepth = 0;
      for (let i = 0; i < tailStmt.length; i++) {
        const ch = tailStmt[i];
        if (tEsc) { tEsc = false; continue; }
        if (tStr !== null) {
          if (ch === "\\") tEsc = true;
          else if (ch === tStr) tStr = null;
          continue;
        }
        if (ch === "'" || ch === '"' || ch === "`") { tStr = ch; continue; }
        if (ch === "(" || ch === "[" || ch === "{") tDepth++;
        else if (ch === ")" || ch === "]" || ch === "}") tDepth = Math.max(0, tDepth - 1);
        else if (ch === "=" && tDepth === 0) {
          const prev = i > 0 ? tailStmt[i - 1] : "";
          const next = i + 1 < tailStmt.length ? tailStmt[i + 1] : "";
          if (prev !== "=" && prev !== "!" && prev !== "<" && prev !== ">" && next !== "=" && next !== ">") {
            tailHasAssign = true;
            break;
          }
        }
      }
    }
    return { code: String(rawCode || ""), trimmed, hasTopReturn, lastSemi, tailHasAssign };
  }

  function buildEvalCandidates(rawCode) {
    const info = scanJsTopLevel(rawCode);
    if (!info.trimmed || info.hasTopReturn) return [info.code];
    const out = [`return (\n${info.trimmed}\n)`];
    if (info.lastSemi >= 0) {
      const prefix = info.trimmed.slice(0, info.lastSemi + 1);
      const lastStmt = info.trimmed.slice(info.lastSemi + 1).trim();
      if (lastStmt && !NON_EXPR_STMT_RE.test(lastStmt) && !info.tailHasAssign) {
        out.push(`${prefix}\nreturn (\n${lastStmt}\n);`);
      }
    }
    out.push(info.code);
    return out;
  }

  function safeStringifyEval(val) {
    if (typeof val === "string") return val;
    if (val === null) return "null";
    if (typeof val === "number" || typeof val === "boolean" || typeof val === "bigint") {
      return String(val);
    }
    try {
      const seen = new WeakSet();
      const s = JSON.stringify(val, (_k, v) => {
        if (typeof v === "bigint") return String(v);
        if (v && typeof v === "object") {
          if (seen.has(v)) return "[Circular]";
          seen.add(v);
        }
        return v;
      });
      if (s !== undefined) return s;
    } catch (_) {}
    try {
      return String(val);
    } catch (_) {
      return "[Unserializable]";
    }
  }

  function toCloneableEval(val) {
    if (val === undefined || val === null) return null;
    if (typeof val === "string" || typeof val === "number" || typeof val === "boolean") return val;
    if (typeof val === "bigint") return String(val);
    try {
      return JSON.parse(safeStringifyEval(val));
    } catch (_) {
      return safeStringifyEval(val);
    }
  }

  async function runInPageEval(rawCode) {
    const AsyncFn = Object.getPrototypeOf(async function () {}).constructor;
    const candidates = buildEvalCandidates(rawCode);
    let fn = null;
    let lastSyntaxErr = null;
    for (let i = 0; i < candidates.length; i++) {
      try {
        fn = new AsyncFn(candidates[i]);
        break;
      } catch (synErr) {
        lastSyntaxErr = synErr;
        if (isCspEvalError(synErr)) throw new CspCompileError(synErr.message);
        if (synErr.name !== "SyntaxError") throw synErr;
      }
    }
    if (!fn) throw lastSyntaxErr || new SyntaxError("Invalid JavaScript in eval()");
    const out = await fn();
    return typeof out === "function" ? await out() : out;
  }

  // A host wait can split one form into several in-page calls. Keep checks
  // private to this runtime and consume them only in the same agent's batch.
  const pendingWrites = new WeakMap();

  // A function supplied via CDP also works on pages with a strict CSP.
  async function verify(spec, predicate) {
    const start = performance.now();
    const deadline = start + (spec.timeoutMs ?? 3000);
    const elapsed = () => Math.round(performance.now() - start);
    const fields = Object.keys(spec).filter(k => k !== "timeoutMs");
    let missing;
    do {
      missing = fields.find(k =>
        (k === "text" && !getVisiblePageText().includes(spec.text)) ||
        (k === "selector" && !matchSingleSelectorOrUid(spec.selector, true)) ||
        (k === "urlContains" && !location.href.includes(spec.urlContains)));
      if (!missing && predicate) {
        let timer;
        try {
          const ok = await Promise.race([
            Promise.resolve(predicate()).then(v => typeof v === "function" ? v() : v),
            new Promise(resolve => { timer = setTimeout(() => resolve(false), Math.max(0, deadline - performance.now())); })
          ]);
          if (!ok) missing = "js";
        } catch (err) {
          if (err instanceof CspCompileError) return null;
          missing = "js";
        } finally {
          clearTimeout(timer);
        }
      }
      if (!missing) return { ok: true, matched: fields.join("+"), ms: elapsed() };
      const remaining = deadline - performance.now();
      if (remaining <= 0) break;
      await new Promise(r => setTimeout(r, Math.min(15, remaining)));
    } while (performance.now() < deadline);
    return { ok: false, missing, ms: elapsed() };
  }

  function visibleModals() {
    return Array.from(document.querySelectorAll('dialog[open],[role="alertdialog"],[aria-modal="true"]')).filter(isVisible);
  }

  function modalLines(modal) {
    const controls = modal.querySelectorAll('button,input,select,textarea,a[href],[role="button"]');
    return [modal, ...Array.from(controls).filter(isVisible).slice(0, 12)].map(el =>
      `+ ${getUid(el)} ${el === modal ? "dialog" : getRole(el)} ${JSON.stringify(getLabel(el))}`);
  }

  const SHORTHAND_VERBS = [
    ["click", "target"], ["tap", "target"], ["fill", "value"], ["set", "value"],
    ["type", "text"], ["select", "value"], ["upload", "files"], ["move", "target"],
    ["hover", "target"], ["press", "key"], ["key", "key"], ["waitFor", "target"],
    ["wait_for", "target"], ["waitUntil", "target"], ["waitForCaptchaClear", "timeoutMs"], ["wait", "ms"], ["sleep", "ms"],
    ["captchaStatus", ""], ["detectCaptcha", ""], ["delay", "ms"], ["settle", "ms"], ["eval", "code"], ["evaluate", "code"],
    ["screenshot", "path"], ["ocr", ""], ["errors", ""], ["clearErrors", ""]
  ];
  function normalizeStepInPage(rawStep) {
    if (!rawStep || typeof rawStep !== "object" || rawStep.op || rawStep.action) return rawStep || {};
    for (let v = 0; v < SHORTHAND_VERBS.length; v++) {
      const [verb, paramKey] = SHORTHAND_VERBS[v];
      const mk = Object.prototype.hasOwnProperty.call(rawStep, verb)
        ? verb
        : (Object.prototype.hasOwnProperty.call(rawStep, verb.toLowerCase()) ? verb.toLowerCase() : null);
      if (!mk) continue;
      const val = rawStep[mk];
      const out = { ...rawStep, op: verb };
      delete out[mk];
      if (val && typeof val === "object" && !Array.isArray(val)) {
        for (const [rk, rv] of Object.entries(val)) {
          if (out[rk] === undefined) out[rk] = rv;
        }
      } else if (paramKey && typeof val !== "boolean" && val !== undefined && val !== null && out[paramKey] === undefined) {
        out[paramKey] = val;
      }
      return out;
    }
    return rawStep;
  }
  // The only light-DOM change is mounting/unmounting this empty host. Neither
  // its lifetime nor the contents of its shadow tree count as page activity.
  const marks = new Map();
  let overlay, resizeObserver, markId = 0;
  const palette = {accent: "#095c49", ocean: "#0b6bcb", signal: "#b53f15"};

  function isOverlay(node) {
    return node?.nodeType === 1 && Element.prototype.getAttribute.call(node, "data-fmu-overlay") === "1";
  }

  function pageChanged(records) {
    return records.some(r => {
      if (isOverlay(r.target)) return false;
      if (r.type !== "childList" || r.target !== document.documentElement) return true;
      return [...r.addedNodes, ...r.removedNodes].some(n => !isOverlay(n));
    });
  }

  function normAnnotationLabel(s) {
    return cleanStr(s, 200).toLowerCase();
  }

  function isVisiblySized(el) {
    if (!el || !el.isConnected || !isVisible(el)) return false;
    const st = window.getComputedStyle(el);
    if (st.clip === "rect(0px, 0px, 0px, 0px)" || st.clipPath === "inset(50%)") return false;
    const r = getEffectiveRect(el);
    return r.width > 1 && r.height > 1;
  }

  function visibleElementLabel(el) {
    if (!el || !el.isConnected) return "";
    const tag = tagOf(el);
    if (tag === "input") {
      const type = String((el.getAttribute && el.getAttribute("type")) || "text").toLowerCase();
      if (type === "submit" || type === "button" || type === "reset") {
        return cleanStr(el.value || "", 200);
      }
      if (el.id) {
        const lbl = document.querySelector(`label[for="${cssEscape(el.id)}"]`);
        if (lbl && isVisiblySized(lbl)) return visibleElementLabel(lbl);
      }
      return "";
    }
    if (tag === "textarea" || isContentEditableEl(el)) {
      if (el.id) {
        const lbl = document.querySelector(`label[for="${cssEscape(el.id)}"]`);
        if (lbl && isVisiblySized(lbl)) return visibleElementLabel(lbl);
      }
      return "";
    }
    if (tag === "select") {
      const opt = el.selectedOptions && el.selectedOptions[0];
      if (opt) {
        const optTxt = cleanStr(opt.textContent || "", 200);
        if (optTxt) return optTxt;
      }
      if (el.id) {
        const lbl = document.querySelector(`label[for="${cssEscape(el.id)}"]`);
        if (lbl && isVisiblySized(lbl)) return visibleElementLabel(lbl);
      }
      return "";
    }
    const parts = [];
    const stack = [el];
    while (stack.length) {
      const node = stack.pop();
      if (!node) continue;
      if (node.nodeType === 3) {
        const raw = (node.nodeValue || "").trim();
        if (!raw) continue;
        const parent = node.parentElement;
        if (parent && isVisiblySized(parent)) parts.push(raw);
      } else if (node.nodeType === 1) {
        const t = tagOf(node);
        if (t === "svg" || t === "script" || t === "style" || t === "noscript" || t === "template") continue;
        if (!isVisible(node)) continue;
        const children = node.childNodes;
        for (let i = children.length - 1; i >= 0; i--) stack.push(children[i]);
      }
    }
    return cleanStr(parts.join(" "), 200);
  }

  function resolveAnnotationCaption(kind, step, rawText, visibleLabel) {
    const caption = cleanStr(rawText, 120);
    if (!caption) return "";
    if (kind === "card" || (kind === "label" && step == null)) return caption;
    const vis = normAnnotationLabel(visibleLabel);
    if (vis && normAnnotationLabel(caption) === vis) return "";
    return caption;
  }

  function anchorFor(target) {
    const t = typeof target === "string" ? {uid: target} : target;
    if (!t) return null;
    const ref = t.uid || t.ref || t.target || t.selector || t.css || t.locator || t.label || t.id || t.name;
    if (ref) {
      const ocr = String(ref).startsWith("@ocr") && resolveOcrTarget(ref);
      const uid = ocr ? ocr.canvasUid : ref;
      // Never rebind a detached UID by fuzzy label during a preview.
      const el = String(uid).startsWith("@") ? uidToRef.get(uid)?.deref() : resolveEl(uid);
      if (!el || !isVisible(el) || el.checkVisibility?.({checkOpacity: true}) === false) return null;
      const r = getEffectiveRect(el);
      if (ocr && !(ocr.x >= r.left && ocr.x < r.right && ocr.y >= r.top && ocr.y < r.bottom)) return null;
      return {
        el,
        description: ocr ? ocr.uid + " " + ocr.label : [getUid(el), getRole(el), getLabel(el)].join(" ").trim(),
        visibleLabel: ocr ? ocr.label : visibleElementLabel(el),
        measure() {
          const b = getEffectiveRect(el);
          return ocr ? [b.x - r.x + ocr.x - ocr.w / 2, b.y - r.y + ocr.y - ocr.h / 2, ocr.w, ocr.h]
                     : [b.left, b.top, b.width, b.height];
        }
      };
    }
    const relative = Number.isFinite(t.rx) && Number.isFinite(t.ry);
    if (relative && (t.rx < 0 || t.rx > 1 || t.ry < 0 || t.ry > 1)) return null;
    if (!relative && !(Number.isFinite(t.x) && Number.isFinite(t.y))) return null;
    return {description: "point", visibleLabel: "", measure() {
      const x = relative ? t.rx * innerWidth : t.x, y = relative ? t.ry * innerHeight : t.y;
      return [x - (t.w == null ? 10 : 0), y - (t.h == null ? 10 : 0), t.w ?? 20, t.h ?? 20];
    }};
  }

  function markNode(kind, step, caption, color) {
    const node = document.createElement("div");
    let arrow;
    Object.assign(node.style, {position: "absolute", pointerEvents: "none", boxSizing: "border-box",
      color, font: "600 13px -apple-system, BlinkMacSystemFont, sans-serif", fontVariantNumeric: "tabular-nums"});
    if (kind === "arrow") {
      arrow = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      const path = document.createElementNS(arrow.namespaceURI, "path");
      path.setAttribute("d", "M2 2 L31 31 M19 31 H31 V19");
      path.setAttribute("stroke-width", "2");
      path.setAttribute("stroke", color);
      path.setAttribute("fill", "none");
      Object.assign(arrow.style, {position: "absolute", width: "32px", height: "32px"});
      arrow.append(path);
      node.append(arrow);
    } else if (kind !== "label") {
      node.style.border = "1px solid currentColor";
      node.style.borderRadius = kind === "circle" ? "50%" : "6px";
    }
    const tag = document.createElement("div");
    Object.assign(tag.style, {position: "absolute", display: "flex", alignItems: "center", width: "max-content",
      borderRadius: "6px", overflow: "hidden", maxWidth: "min(320px, 95vw)", background: color, color: "#fff"});
    if (step) {
      const badge = document.createElement("span");
      badge.textContent = String(step);
      Object.assign(badge.style, {minWidth: "24px", textAlign: "center", lineHeight: "24px"});
      tag.append(badge);
    }
    if (caption) {
      const text = document.createElement("span");
      text.textContent = caption;
      Object.assign(text.style, {padding: kind === "card" ? "10px 12px" : "5px 8px", background: "#f7fafc",
        color: "#0c1720", border: "1px solid #c4d1dc", borderRadius: step ? "0 6px 6px 0" : "6px",
        whiteSpace: kind === "card" ? "normal" : "nowrap", overflowWrap: "anywhere", textOverflow: "ellipsis", overflow: "hidden"});
      tag.append(text);
    }
    if (tag.childElementCount) node.append(tag);
    return {node, tag, arrow};
  }

  function positionMarks() {
    if (overlay && !overlay.isConnected) { clearAnnotations(); return; }
    const gone = [];
    for (const [id, mark] of marks) {
      const {node, tag, anchor} = mark;
      if (anchor.el && !anchor.el.isConnected) { gone.push(id); continue; }
      const [x, y, w, h] = anchor.measure();
      node.hidden = (anchor.el && !isVisible(anchor.el)) || !w || !h || x >= innerWidth || y >= innerHeight || x + w <= 0 || y + h <= 0;
      Object.assign(node.style, {left: x+"px", top: y+"px", width: w+"px", height: h+"px"});
      if (mark.arrow) Object.assign(mark.arrow.style, {
        left: x < 34 ? "100%" : "-32px", top: y < 34 ? "100%" : "-32px",
        transform: "scale(" + (x < 34 ? -1 : 1) + "," + (y < 34 ? -1 : 1) + ")"
      });
      // Leave room for a form's own label above the left edge of wide fields.
      const tw = tag.offsetWidth, th = tag.offsetHeight;
      const left = w >= 200 && w > tw + 80 ? w - tw - 2 : 0;
      tag.style.left = Math.max(2-x, Math.min(left, innerWidth-x-tw-3)) + "px";
      tag.style.top = (y >= th+5 ? -th-4 : Math.min(h+3, innerHeight-y-th-3)) + "px";
    }
    if (gone.length) clearAnnotations(gone);
  }

  function escapeMarks(e) { if (e.key === "Escape") clearAnnotations(); }

  function mountOverlay() {
    overlay = document.createElement("div");
    overlay.dataset.fmuOverlay = "1";
    overlay.setAttribute("aria-hidden", "true");
    const style = overlay.style;
    for (const [key, val] of Object.entries({position: "fixed", inset: "0", margin: "0", padding: "0", border: "0", background: "transparent", "pointer-events": "none",
        "z-index": "2147483647", overflow: "hidden", display: "block"})) style.setProperty(key, val, "important");
    overlay.attachShadow({mode: "open"});
    document.documentElement.append(overlay);
    resizeObserver = new ResizeObserver(positionMarks);
    window.addEventListener("scroll", positionMarks, true);
    window.addEventListener("resize", positionMarks);
    window.addEventListener("keydown", escapeMarks, true);
  }

  function clearAnnotations(ids, reuse = false) {
    const before = marks.size;
    for (const id of ids ?? marks.keys()) {
      const mark = marks.get(id);
      if (!mark) continue;
      clearTimeout(mark.timer);
      mark.node.remove();
      marks.delete(id);
      const el = mark.anchor.el;
      if (el && !Array.from(marks.values()).some(m => m.anchor.el === el)) resizeObserver.unobserve(el);
    }
    if (!marks.size && overlay && !reuse) {
      resizeObserver.disconnect();
      window.removeEventListener("scroll", positionMarks, true);
      window.removeEventListener("resize", positionMarks);
      window.removeEventListener("keydown", escapeMarks, true);
      overlay.remove();
      overlay = null;
    }
    return before - marks.size;
  }

  function annotate(items, preview = false) {
    if (preview && items.length > 99) throw new Error("preview supports up to 99 steps");
    const plan = items.map((item, i) => {
      const kind = preview ? "step" : item.kind ?? "box";
      const step = preview ? i + 1 : item.step ?? (kind === "step" ? i+1 : null);
      const ttl = item.ttlMs ?? 8000;
      const color = item.color ?? "accent";
      if (!["box","circle","arrow","step","label","card"].includes(kind)
          || (step != null && (!Number.isInteger(step) || step < 1 || step > 99))
          || !Number.isInteger(ttl) || ttl < 0
          || !(Object.hasOwn(palette, color) || /^#[0-9a-f]{6}$/i.test(color))) throw new Error("Invalid annotation");
      const anchor = anchorFor(item.target ?? item);
      const box = anchor?.measure();
      const [x, y, w, h] = box || [];
      const id = String(item.id ?? "@mark" + (++markId));
      if ((preview && anchor?.el && !resolveTrustedClickPoint(anchor.el))
          || !box || !box.every(Number.isFinite) || w <= 0 || h <= 0 || x+w <= 0 || y+h <= 0 || x >= innerWidth || y >= innerHeight)
        return {id, error: "target missing, stale or hidden"};
      const caption = resolveAnnotationCaption(kind, step, item.text, anchor.visibleLabel);
      return {id, box, description: anchor.description, mark: {anchor, preview, ttl,
        ...markNode(kind, step, caption, palette[color] || color)}};
    });
    const replace = new Set(plan.map(p => p.id));
    if (replace.size !== plan.length) throw new Error("Duplicate annotation ID");
    if (preview) for (const [id, m] of marks) if (m.preview) replace.add(id);
    clearAnnotations(replace, plan.some(p => p.mark));
    for (const {id, mark} of plan) {
      if (!mark) continue;
      if (!overlay) mountOverlay();
      mark.node.dataset.id = id;
      overlay.shadowRoot.append(mark.node);
      marks.set(id, mark);
      if (mark.anchor.el) resizeObserver.observe(mark.anchor.el);
      if (mark.ttl) mark.timer = setTimeout(() => clearAnnotations([id]), mark.ttl);
    }
    positionMarks();
    return plan.map(({mark, ...result}) => result);
  }

  function visualBatch(req) {
    if (req.url && new URL(req.url, location.href).href !== location.href)
      return "Error: preview URL differs from the open tab";
    if (req.clearAnnotations) {
      return "# annotations cleared=" + clearAnnotations(req.clearAnnotations === true ? null : req.clearAnnotations);
    }
    const dry = !!req.dryRun;
    const items = dry ? (req.previewSteps || req.steps || []).map(raw => {
      const s = normalizeStepInPage(raw);
      return {target: s, text: s.caption ?? (s.op || s.action || s.text), ttlMs: req.ttlMs};
    }) : req.annotate;
    const plan = annotate(items, dry);
    const count = plan.filter(p => !p.error).length;
    return ["# " + (dry ? "dry_run" : "annotations") + " resolved=" + count + "/" + items.length,
      ...plan.map((p, i) => (i+1) + " " + p.id + " " + (p.error ? "error=" + p.error :
        "box=" + JSON.stringify(p.box) + " " + p.description))].join("\n");
  }

  async function executeBatch(req, inheritedWrites) {
    if (req.dryRun || req.annotate || req.clearAnnotations) {
      return {lines: visualBatch(req).split("\n"), errors: [], seq: store.mutationSeq};
    }
    if (req.steps?.length === 1 && req.steps[0].op === "prepareAutofill") {
      const plan = prepareAutofill(req.steps[0]);
      return { url: location.href, title: document.title, rawEvalValues: [plan], errors: [], lines: [] };
    }
    checkFormTarget(req.formTarget);
    if (req.macroDocument && req.macroDocument !== store.waitDocument) {
      throw new Error("Guarded macro interrupted by navigation");
    }
    const tBatchStart = performance.now();
    store.navigating = false;
    if (req.strictCsp) {
      store.strictCsp = true;
    }
    if (req.virtualTools) {
      registerVirtualTools(req.virtualTools);
    }
    if (req.ocrTargets) {
      registerOcrTargets(req.ocrTargets);
    }
    const agentId = String(req.agent || "default");
    const st = getAgentState(agentId);
    const steps = req.steps || [];
    const formBatch = req.formBatchId || req.formTarget || steps.some(s => /^(fill|set|type|select|upload|webmcp|calltool)$/i.test(s.op || s.action));
    const totalSteps = req.totalSteps ?? steps.length;
    const watch = req.abortOnModal !== false && totalSteps > 1;
    // A trusted click can return to the host and resume in another slice.
    if (watch && (!req.batchId || st.watch?.id !== req.batchId)) {
      st.watch = { id: req.batchId, known: new Set(visibleModals()), path: location.pathname, origin: location.origin };
    }
    const compact = req.observe === "header" || (req.observe === "verify" && !!req.expect);
    const query = String(req.query || "");
    const foldTables = req.fullTable !== true;
    const fullPage = req.fullPage === true;
    const viewChanged = (query !== st.lastQuery) || (foldTables !== st.lastFoldTables) || (fullPage !== st.lastFullPage);
    const newDocument = !st.lastLinesByUid.size && (req.watchOffset > 0 || req.stepOffset > 0);
    const forceFull = req.diff === false || req.fullTable === true || req.fullPage === true || viewChanged || newDocument;
    const hadBaseline = st.lastLinesByUid.size > 0 && !viewChanged;

    if (steps.length === 0 && !req.expect && !req.hadPreSteps && req.diff === true && !forceFull && hadBaseline && store.mutationSeq === st.lastSnapSeq) {
      const fastMs = +(performance.now() - tBatchStart).toFixed(2);
      return {
        unchanged: true,
        crc: st.lastCrc,
        seq: store.mutationSeq,
        count: st.lastLinesByUid.size,
        cursor: st.cursor,
        canvases: [],
        captcha: captchaHandoffPayload(),
        timings: { execMs: 0, settleMs: 0, snapMs: fastMs, totalInPageMs: fastMs },
        lines: [`= unchanged (crc=${st.lastCrc}, seq=${store.mutationSeq})`]
      };
    }

    if (!hadBaseline && !forceFull && !query && steps.length > 0 && !req.skipSnapshot && !compact) {
      const base = collectSnapshot("", 180, foldTables, fullPage);
      st.lastLinesByUid = base.currentMap;
      st.lastCrc = base.newCrc;
      st.lastSnapSeq = store.mutationSeq;
      st.lastQuery = "";
      st.lastFoldTables = foldTables;
      st.lastFullPage = fullPage;
    }

    const errors = [];
    const evalOutputs = [];
    const rawEvalValues = [];
    const escalations = [];
    const stepOffset = Number(req.stepOffset || 0);
    const tExecStart = performance.now();
    let ranMacro = false;

    const makeNavigatedEarlyReturn = (nextIdx) => ({
      navigated: true,
      nextStepIndex: nextIdx,
      url: location.href,
      title: document.title,
      errors,
      evalOutputs,
      rawEvalValues,
      escalations,
      cursor: st.cursor,
      canvases: [],
      captcha: captchaHandoffPayload(),
      timings: {
        execMs: +(performance.now() - tExecStart).toFixed(2),
        settleMs: 0,
        snapMs: 0,
        totalInPageMs: +(performance.now() - tBatchStart).toFixed(2)
      },
      lines: []
    });

    const makeCdpClickReturn = (nextIdx, x, y) => ({
      cdpClick: { x: Math.round(x * 100) / 100, y: Math.round(y * 100) / 100 },
      nextStepIndex: nextIdx,
      url: location.href,
      title: document.title,
      errors,
      evalOutputs,
      rawEvalValues,
      escalations,
      cursor: st.cursor,
      canvases: [],
      captcha: captchaHandoffPayload(),
      timings: {
        execMs: +(performance.now() - tExecStart).toFixed(2),
        settleMs: 0,
        snapMs: 0,
        totalInPageMs: +(performance.now() - tBatchStart).toFixed(2)
      },
      lines: []
    });

    const makeCaptchaSolverReturn = (nextIdx, cap) => ({
      captchaSolverNeeded: cap,
      nextStepIndex: nextIdx,
      url: location.href,
      title: document.title,
      errors,
      evalOutputs,
      rawEvalValues,
      escalations,
      cursor: st.cursor,
      canvases: [],
      captcha: captchaHandoffPayload(),
      timings: {
        execMs: +(performance.now() - tExecStart).toFixed(2),
        settleMs: 0,
        snapMs: 0,
        totalInPageMs: +(performance.now() - tBatchStart).toFixed(2)
      },
      lines: []
    });

    const makeSolveCaptchaStepReturn = (nextIdx, cap, stepSpec) => ({
      solveCaptchaStep: {
        captcha: cap,
        timeoutMs: Number(stepSpec.timeoutMs ?? stepSpec.timeout ?? 120000) || 120000,
        useSolver: stepSpec.useSolver !== false && stepSpec.use_solver !== false,
        agentVision: stepSpec.agentVision !== false && stepSpec.agent_vision !== false,
        optional: Boolean(stepSpec.optional)
      },
      nextStepIndex: nextIdx,
      url: location.href,
      title: document.title,
      errors,
      evalOutputs,
      rawEvalValues,
      escalations,
      cursor: st.cursor,
      canvases: [],
      captcha: captchaHandoffPayload(),
      timings: {
        execMs: +(performance.now() - tExecStart).toFixed(2),
        settleMs: 0,
        snapMs: 0,
        totalInPageMs: +(performance.now() - tBatchStart).toFixed(2)
      },
      lines: []
    });

    const makeCdpInputReturn = (nextIdx, inputSpec) => ({
      cdpInput: inputSpec,
      nextStepIndex: nextIdx,
      url: location.href,
      title: document.title,
      errors,
      evalOutputs,
      rawEvalValues,
      escalations,
      cursor: st.cursor,
      canvases: [],
      captcha: captchaHandoffPayload(),
      timings: {
        execMs: +(performance.now() - tExecStart).toFixed(2),
        settleMs: 0,
        snapMs: 0,
        totalInPageMs: +(performance.now() - tBatchStart).toFixed(2)
      },
      lines: []
    });

    if (store.navigating) return makeNavigatedEarlyReturn(0);

    if (req.virtualMacro || req.macroDocument) {
      for (const raw of steps) {
        const step = normalizeStepInPage(raw);
        if (req.virtualMacro && step.required) throw new Error("Required waits must run through the host");
        if (step.chromeTabId !== undefined && step.chromeTabId !== req.formTarget?.tabId) {
          throw new Error("Macro form target tab mismatch");
        }
        if (step.formDocument !== undefined && step.formDocument !== store.waitDocument) {
          throw new Error("Autofill document changed. Prepare the form again.");
        }
        for (const key of ["targetOrigin", "target_origin", "expectedOrigin", "expected_origin"]) {
          if (key in step && new URL(step[key]).origin !== location.origin) {
            throw new Error("Macro form target origin mismatch");
          }
        }
      }
    }

    if (steps.length > 0) {
      for (const mount of queryAllDeep("[data-fmu-upload-mount]")) mount.remove();
      for (const old of Array.from(queryAllDeep("[data-fmu-upload-uid]"))) {
        old.removeAttribute("data-fmu-upload-uid");
      }
    }

    const pending = req.formBatchId && pendingWrites.get(st);
    const writes = inheritedWrites || (pending && pending.id === req.formBatchId ? pending.writes : new Map());
    // Trusted input returns to the host mid-loop. Register this same map
    // before dispatch so every continuation sees writes made so far.
    if (req.formBatchId) pendingWrites.set(st, { id: req.formBatchId, writes });
    const checkClick = async el => {
      const button = el?.closest?.("button,input") || el;
      if (!button?.form || !["submit", "image"].includes(button.type)) return;
      const form = button.form;
      // Let the focused field's blur/change handlers run before handing
      // the click to Chrome, while all earlier field checks still apply.
      button.focus({ preventScroll: true });
      await new Promise(resolve => setTimeout(resolve, 0));
      if (button.form !== form || !["submit", "image"].includes(button.type)) {
        throw new FormValidationError("Submit control changed");
      }
      checkFormTarget(req.formTarget);
      validateSubmission(form, button, writes);
    };
    let pendingFile = false;
    for (let i = 0; i < steps.length; i++) {
      if (formBatch && errors.length) break;
      const s = normalizeStepInPage(steps[i] || {});
      let op = String(s.op || s.action || "").trim().toLowerCase();
      let targetRef = s.uid || s.ref || s.target || s.selector || s.css || s.locator || s.label || s.id || s.name;
      if (!targetRef && s.text !== undefined && (op === "click" || op === "move" || op === "hover" || op === "cursor" || op === "point" || op === "select" || op === "upload")) {
        targetRef = s.text;
      }
      const stepValue = s.value !== undefined ? s.value : s.text;
      const stepNum = stepOffset + i + 1;
      if ((!op || op === "expect") && s.expect) continue;
      if (req.formTarget) {
        try {
          checkFormTarget(req.formTarget);
        } catch (err) {
          errors.push(`step ${stepNum} (${op}): ${err.message || err}`);
          break;
        }
      }
      if (watch) {
        const w = st.watch;
        const checkStart = performance.now();
        const reading = ["wait", "sleep", "delay", "settle", "waitfor", "wait_for", "waituntil", "text", "readtext", "snapshot", "diff"].includes(op);
        let modal, reason;
        const position = (req.watchOffset || 0) + stepNum;
        if (position > 1 && !reading) {
          const open = visibleModals();
          for (const old of w.known) if (!open.includes(old)) w.known.delete(old);
          modal = open.filter(el => !w.known.has(el)).pop();
          if (modal) {
            const target = s.x != null && s.y != null ? document.elementFromPoint(s.x, s.y) :
              (targetRef ? resolveEl(targetRef) :
               (["press", "key", "type"].includes(op) ? document.activeElement : null));
            if (!target || !modal.contains(target)) reason = "unexpected_modal";
          }
          if (!reason && !w.navigation && (w.origin !== location.origin || (!req.formTarget?.document && w.path !== location.pathname))) {
            reason = "unexpected_navigation";
          }
        }
        if (reason) {
          const lines = modal ? modalLines(modal) : [];
          const ms = +(performance.now() - checkStart).toFixed(3);
          return { ...makeNavigatedEarlyReturn(i), navigated: false, lines,
            needs_replan: { reason, at_step: position, total: totalSteps, completed: position - 1, ms } };
        }
        if (!reading) {
          w.path = location.pathname;
          w.origin = location.origin;
          w.navigation = ["goto", "open", "navigate", "submit"].includes(op) ||
            (op === "click" && !!resolveEl(targetRef)?.closest('a[href],button[type="submit"],input[type="submit"],form button:not([type])')) ||
            (["press", "key"].includes(op) && s.key === "Enter");
        }
      }
      if (!op) {
        if (!s.optional) {
          errors.push(`step ${stepNum}: missing 'op' (or 'action') field; valid ops: click, fill, set, type, select, upload, move, press, key, waitFor, wait, text, eval, callTool`);
        }
        continue;
      }
      if (op === "press" && targetRef && String(targetRef).startsWith("@") && !s.key) {
        op = "click";
      }
      if (op === "hover" || op === "cursor" || op === "point") {
        op = "move";
      }
      if (op === "waitforcaptchaclear" || op === "wait_for_captcha_clear") {
        op = "waitfor";
        if (s.captchaClear === undefined && s.captcha_clear === undefined) s.captchaClear = true;
      }
      if (!VALID_WEB_OPS.has(op)) {
        if (!s.optional) {
          errors.push(`step ${stepNum}: unsupported op '${op}'; valid ops: click, fill, set, type, select, upload, move, press, key, waitFor, waitForCaptchaClear, wait, captchaStatus, text, eval, callTool`);
        }
        continue;
      }
      try {
        checkFormTarget(req.formTarget);
        checkWrites(writes);
        // Implicit file fills can collect several input IDs for the host.
        // A dependent action must wait for host confirmation of each upload.
        const nextFile = pendingFile && targetRef && resolveEl(targetRef);
        if (pendingFile && (!["fill", "set", "type"].includes(op) || nextFile?.type !== "file")) {
          throw new Error("Use an upload step before dependent actions");
        }
        const hasWaitCond = (
          s.text !== undefined || s.anyText !== undefined || s.selector !== undefined
          || s.url !== undefined || s.gone !== undefined || s.textGone !== undefined
          || s.selectorGone !== undefined || s.js !== undefined || s.expr !== undefined
          || s.changeJs !== undefined || s.changeExpr !== undefined
          || s.captchaClear !== undefined || s.captcha_clear !== undefined
        );
        if (op === "captchastatus" || op === "captcha_status" || op === "detectcaptcha" || op === "detect_captcha") {
          const capRes = inspectCaptchaChallenge();
          evalOutputs.push(safeStringifyEval(capRes));
          if (req.returnRawEval) rawEvalValues.push(toCloneableEval(capRes));
          continue;
        }
        if (op === "captchatiles" || op === "captcha_tiles") {
          const rawTiles = Array.isArray(s.tiles) ? s.tiles : (s.value !== undefined ? [].concat(s.value) : []);
          return {
            ...makeSolveCaptchaStepReturn(i + 1, inspectCaptchaChallenge(), s),
            solveCaptchaStep: undefined,
            captchaTilesStep: {
              tiles: rawTiles.map(Number).filter(n => Number.isInteger(n) && n > 0),
              verify: s.verify !== false,
              reload: Boolean(s.reload),
              optional: Boolean(s.optional)
            }
          };
        }
        if (op === "solvecaptcha" || op === "solve_captcha" || op === "captchasolve") {
          const capNow = inspectCaptchaChallenge();
          if (capNow.detected && capNow.humanRequired) {
            return makeSolveCaptchaStepReturn(i + 1, capNow, s);
          }
          evalOutputs.push(`solveCaptcha: no blocking challenge (${capNow.detected ? "already solved" : "none detected"})`);
          continue;
        }
        if (op === "waitfor" || op === "wait_for" || op === "waituntil" || (op === "wait" && hasWaitCond)) {
          const wRes = await waitForCondition(s, String(req.intendedUrl || ""), {
            defaultHandoff: Boolean(req.defaultCaptchaHandoff),
            solverAvailable: Boolean(req.captchaSolverAvailable),
            canCdpClick: Boolean(req.cdpClick)
          });
          if (wRes.navigating || store.navigating) return makeNavigatedEarlyReturn(i + 1);
          if (wRes.captchaClick) {
            store.mutationSeq++;
            const capRet = makeCdpClickReturn(i, wRes.captchaClick.x, wRes.captchaClick.y);
            capRet.captchaClick = true;
            return capRet;
          }
          if (wRes.captchaSolverNeeded) {
            return makeCaptchaSolverReturn(i, wRes.captchaSolverNeeded);
          }
          if (wRes.waitEvalCsp) {
            escalations.push({
              step: stepNum,
              reason: "wait_eval_csp",
              code: wRes.code,
              change: Boolean(wRes.change),
              timeoutMs: wRes.timeoutMs,
              intervalMs: wRes.intervalMs || 250,
              desc: wRes.desc,
              optional: Boolean(s.optional)
            });
            continue;
          }
          if (wRes.ok && s.required && wRes.evalOutput === undefined) {
            rawEvalValues.push({ confirmed: true });
          }
          if (wRes.ok && wRes.evalOutput !== undefined) {
            evalOutputs.push(wRes.evalOutput);
            if (req.returnRawEval) rawEvalValues.push(wRes.evalRaw);
          }
          if (wRes.botChallenge) {
            const capInfo = (wRes.captcha && typeof wRes.captcha === "object") ? wRes.captcha : null;
            escalations.push({ step: stepNum, reason: "bot_challenge", kind: wRes.botChallenge, captcha: capInfo });
            if (!s.optional) {
              const elapsedTxt = wRes.elapsedMs !== undefined ? `${wRes.elapsedMs}ms` : `${wRes.timeoutMs}ms`;
              const capWhere = `${location.host || location.hostname || "local-page"}${location.pathname}`;
              errors.push(`step ${stepNum} (waitFor): CAPTCHA still unsolved after ${elapsedTxt} — ${wRes.botChallenge} at ${capWhere}. Stay autonomous before involving the user: run tab.solveCaptcha({timeoutMs:60000}) in the same pinned tab (checkbox clicks can miss; reCAPTCHA grids come back as a screenshot to answer with tab.captchaTiles). Never refresh, replace, or move the challenge tab. Last resort only: ask the user to finish it visibly in the pinned tab, then resume with tab.waitForCaptchaClear(120000). If this tab is headless, configure a solver service or reopen with mode="chrome" while waiting for ${wRes.desc}`);
            }
            continue;
          }
          if (wRes.loginRedirect) {
            if (!s.optional) {
              errors.push(`step ${stepNum} (waitFor): aborted early after ${wRes.elapsedMs}ms — unexpected login redirect detected (${wRes.loginRedirect}) while waiting for ${wRes.desc}${wRes.contextHint || ""}`);
            }
            continue;
          }
          if (wRes.failOnMatched) {
            if (!s.optional) {
              errors.push(`step ${stepNum} (waitFor): aborted early after ${wRes.elapsedMs}ms — failOn matched ${JSON.stringify(wRes.failOnMatched)} while waiting for ${wRes.desc}${wRes.contextHint || ""}`);
            }
            continue;
          }
          if (wRes.terminalError) {
            if (!s.optional) {
              errors.push(`step ${stepNum} (waitFor): aborted early after ${wRes.elapsedMs}ms — error page detected (${wRes.terminalError} at ${location.host}${location.pathname}) while waiting for ${wRes.desc}${wRes.contextHint || ""}`);
            }
            continue;
          }
          if (!wRes.ok && !s.optional) {
            errors.push(`step ${stepNum} (waitFor): timed out after ${wRes.timeoutMs}ms waiting for ${wRes.desc}${wRes.contextHint || ""}`);
          }
          continue;
        }
        if (op === "wait" || op === "sleep" || op === "delay" || op === "settle") {
          await new Promise(r => setTimeout(r, Number(s.ms || 25)));
          if (store.navigating) return makeNavigatedEarlyReturn(i + 1);
          continue;
        }
        if (op === "text" || op === "readtext" || op === "readmain") {
          const selArg = String(s.selector || s.target || s.uid || "");
          const txtOut = extractReadableText(selArg, Number(s.maxChars || 4000));
          evalOutputs.push(txtOut);
          if (req.returnRawEval) rawEvalValues.push(txtOut);
          continue;
        }
        if (
          op === "snapshot" || op === "diff" || op === "ocr"
          || op === "screenshot" || op === "viewport" || op === "setviewport"
          || op === "resetviewport" || op === "errors" || op === "clearerrors"
        ) {
          continue;
        }
        if (op === "eval" || op === "evaluate") {
          const code = String(s.code ?? s.js ?? s.script ?? s.expression ?? s.expr ?? stepValue ?? "");
          if (store.strictCsp) {
            escalations.push({ step: stepNum, reason: "eval_csp", code, guarded: req.guarded, macroDocument: req.macroDocument, cached: true, maxChars: s.maxChars });
            continue;
          }
          try {
            const res = await runInPageEval(code);
            if (res !== undefined) evalOutputs.push(safeStringifyEval(res));
            if (req.returnRawEval) rawEvalValues.push(toCloneableEval(res));
          } catch (evalErr) {
            if (evalErr instanceof CspCompileError) {
              store.strictCsp = true;
              escalations.push({ step: stepNum, reason: "eval_csp", code, guarded: req.guarded, macroDocument: req.macroDocument, maxChars: s.maxChars });
            } else {
              throw evalErr;
            }
          }
          if (store.navigating) return makeNavigatedEarlyReturn(i + 1);
          continue;
        }
        if (op === "webmcp" || op === "calltool") {
          const tName = s.tool || s.name || s.target;
          const res = await invokeWebMcp(tName, s.args || stepValue || {}, req.formTarget, writes);
          if (res?.macro) ranMacro = true;
          store.mutationSeq++;
          if (res !== undefined) {
            evalOutputs.push(`webmcp(${tName}): ${safeStringifyEval(res)}`);
          }
          if (store.navigating) return makeNavigatedEarlyReturn(i + 1);
          continue;
        }
        if (op === "press" || op === "key") {
          const key = String(s.key || s.name || stepValue || "Enter");
          const active = document.activeElement || document.body;
          if (req.cdpClick && active && isCrossOriginIframeEl(active)) {
            store.mutationSeq++;
            return makeCdpInputReturn(i + 1, { kind: "key", key });
          }
          active.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
          active.dispatchEvent(new KeyboardEvent("keyup", { key, bubbles: true }));
          if (key === "Enter" && active && active.form) {
            const submitter = ["submit", "image"].includes(active.type) ? active : undefined;
            checkFormTarget(req.formTarget);
            validateSubmission(active.form, submitter, writes);
            submitFormElement(active.form, submitter);
            if (!store.navigating) await new Promise(r => setTimeout(r, 0));
          }
          if (store.navigating) return makeNavigatedEarlyReturn(i + 1);
          continue;
        }

        if ((op === "move" || op === "click") && typeof s.x === "number" && typeof s.y === "number" && !targetRef) {
          const hitEl = document.elementFromPoint(s.x, s.y);
          updateAgentCursor(st, hitEl, op, s.x, s.y);
          if (op === "click") {
            await checkClick(hitEl);
            const vw = window.innerWidth || document.documentElement.clientWidth || 0;
            const vh = window.innerHeight || document.documentElement.clientHeight || 0;
            if (req.cdpClick && s.x >= 0 && s.y >= 0 && s.x < vw && s.y < vh) {
              store.mutationSeq++;
              return makeCdpClickReturn(i + 1, s.x, s.y);
            }
            dispatchCanvasClick({ x: s.x, y: s.y, label: "@xy", uid: "@xy", canvasUid: "" });
            if (!store.navigating) await new Promise(r => setTimeout(r, 0));
            if (store.navigating) return makeNavigatedEarlyReturn(i + 1);
          }
          continue;
        }

        if (op === "type" && !targetRef && !req.formTarget && stepValue !== undefined && req.cdpClick && document.activeElement && isCrossOriginIframeEl(document.activeElement)) {
          store.mutationSeq++;
          return makeCdpInputReturn(i + 1, {
            kind: "type",
            value: String(stepValue ?? ""),
            clear: false
          });
        }

        if (!targetRef) {
          if (!s.optional) {
            errors.push(`step ${stepNum} (${op}): missing target (provide 'uid', 'name', 'target', 'selector', or 'x'/'y')`);
          }
          continue;
        }

        let el = nextFile || resolveEl(targetRef);
        if (s.formField && (!el || fieldIdentity(el) !== s.formField)) {
          throw new Error("Autofill field changed. Prepare the form again.");
        }
        if (!el) {
          const ocrItem = resolveOcrTarget(targetRef);
          if (ocrItem) {
            st.cursor = {
              agent: st.agent,
              x: ocrItem.x,
              y: ocrItem.y,
              uid: ocrItem.uid,
              label: ocrItem.label,
              op
            };
            if (op === "move") {
              continue;
            } else if (op === "click") {
              const vw = window.innerWidth || document.documentElement.clientWidth || 0;
              const vh = window.innerHeight || document.documentElement.clientHeight || 0;
              if (req.cdpClick && ocrItem.x >= 0 && ocrItem.y >= 0 && ocrItem.x < vw && ocrItem.y < vh) {
                store.mutationSeq++;
                return makeCdpClickReturn(i + 1, ocrItem.x, ocrItem.y);
              }
              dispatchCanvasClick(ocrItem);
              if (!store.navigating) await new Promise(r => setTimeout(r, 0));
              if (store.navigating) return makeNavigatedEarlyReturn(i + 1);
              continue;
            } else if (op === "fill" || op === "set" || op === "type") {
              dispatchCanvasClick(ocrItem);
              const textVal = String(stepValue ?? "");
              const active = document.activeElement || document.body;
              for (const ch of textVal) {
                active.dispatchEvent(new KeyboardEvent("keydown", { key: ch, bubbles: true }));
                active.dispatchEvent(new KeyboardEvent("keyup", { key: ch, bubbles: true }));
              }
              continue;
            }
          }
          if (!s.optional) errors.push(`step ${stepNum} (${op}): target not found (${targetRef})`);
          continue;
        }

        if (op === "select" && tagOf(el) === "label" && el.control) {
          el = el.control;
        }

        const scrollEl = (window.getComputedStyle(el).display === "contents" && el.firstElementChild) ? el.firstElementChild : el;
        scrollEl.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
        updateAgentCursor(st, el, op);

        if (op === "click" && req.defaultCaptchaHandoff && !s.captchaPreSolved && s.captchaSolve !== false && isSubmitLikeEl(el)) {
          // Submitting past an unsolved CAPTCHA only earns "please check the box"; solve it
          // in place first, then re-run this click while the token is still fresh.
          const capPre = inspectCaptchaChallenge();
          if (capPre.detected && capPre.humanRequired && ["recaptcha", "hcaptcha", "cloudflare_turnstile"].includes(String(capPre.kind || ""))) {
            const pre = makeSolveCaptchaStepReturn(i, capPre, { timeoutMs: s.captchaTimeoutMs || 120000 });
            pre.solveCaptchaStep.preClick = true;
            return pre;
          }
        }

        if (op === "move") {
          continue;
        } else if (op === "click" || op === "upload") {
          let fileEl = (tagOf(el) === "input" && String(el.type || "").toLowerCase() === "file") ? el : null;
          if (!fileEl && (s.files || op === "upload")) {
            const dialogScope = uploadDialog(el);
            const findScopedFileInput = (root) => {
              if (!root || !root.querySelectorAll) return null;
              const matches = Array.from(queryAllDeep("input[type='file']", root)).filter((inp) => {
                return uploadDialog(inp) === dialogScope;
              });
              return matches.length === 1 ? matches[0] : null;
            };
            fileEl = findScopedFileInput(el);
            if (!fileEl) {
              const lbl = tagOf(el) === "label" ? el : (el.closest && el.closest("label"));
              if (lbl) {
                fileEl = findScopedFileInput(lbl);
                if (!fileEl && lbl.htmlFor) {
                  const lblRoot = lbl.getRootNode ? lbl.getRootNode() : document;
                  const forEl = (lblRoot && lblRoot.getElementById ? lblRoot.getElementById(lbl.htmlFor) : null) || document.getElementById(lbl.htmlFor);
                  if (forEl && tagOf(forEl) === "input" && forEl.type === "file" && uploadDialog(forEl) === dialogScope) {
                    fileEl = forEl;
                  }
                }
              }
            }
            if (!fileEl) {
              let anc = el.parentElement || (el.getRootNode && el.getRootNode().host) || null;
              for (let d = 0; d < 6 && anc && anc !== document.body && anc !== document.documentElement; d++, anc = anc.parentElement || (anc.getRootNode && anc.getRootNode().host) || null) {
                if (dialogScope && !dialogScope.contains(anc)) break;
                const ancTag = tagOf(anc);
                const ancId = String(anc.id || "").toLowerCase();
                if (ancTag === "main" || ancId === "app" || ancId === "root" || ancId === "__next") break;
                const candidate = findScopedFileInput(anc);
                if (candidate) {
                  const isBroadPageForm = ancTag === "form" && d > 0 && anc.querySelectorAll("button, input, textarea, select").length > 6;
                  if (!isBroadPageForm) {
                    fileEl = candidate;
                    break;
                  }
                }
                if (ancTag === "form" || anc === dialogScope) break;
                if (window.getComputedStyle(anc).position === "fixed") break;
              }
            }
            if (!fileEl && dialogScope) {
              fileEl = findScopedFileInput(dialogScope);
            }
            if (!fileEl) {
              const controls = Array.from(queryAllDeep("button, [role='button'], [role='menuitem']", el))
                .filter(node => uploadDialog(node) === dialogScope && isVisible(node)
                  && getCandidateAliases(node).includes(String(targetRef).toLowerCase()));
              fileEl = await captureUploadInput(controls.length === 1 ? controls[0] : el, dialogScope);
            }
          }
          if (fileEl || s.files || op === "upload") {
            if (!fileEl) {
              const elLabel = (el.getAttribute && (el.getAttribute("aria-label") || el.getAttribute("title"))) || (el.textContent || "").trim().slice(0, 60) || targetRef || tagOf(el);
              errors.push(
                `step ${stepNum} (upload): no <input type="file"> associated with target "${elLabel}" (<${tagOf(el)}> ${getUid(el)}); ` +
                `Refusing to fall back to an unrelated page input[type="file"].`
              );
              escalations.push({ step: stepNum, reason: "file_input_missing", uid: getUid(el), handled: true });
              continue;
            }
            if (req.virtualMacro) throw new Error("File uploads must run through the host");
            if (fileEl.disabled || fileEl.matches?.(":disabled")) throw new Error("File input is disabled");
            const fUid = getUid(fileEl);
            fileEl.setAttribute("data-fmu-upload-uid", fUid);
            escalations.push({ step: stepNum, reason: "file_input", uid: fUid });
            continue;
          }
          if (op === "click") await checkClick(el);
          if (req.cdpClick) {
            const pt = resolveTrustedClickPoint(el);
            if (pt) {
              // The next key is routed by document.activeElement. Transfer focus
              // before the trusted click crosses into a different renderer.
              if (isCrossOriginIframeEl(el)) el.focus({ preventScroll: true });
              return makeCdpClickReturn(i + 1, pt.x, pt.y);
            }
          }
          el.focus({ preventScroll: true });
          el.click();
          if (!store.navigating) await new Promise(r => setTimeout(r, 0));
          if (store.navigating) return makeNavigatedEarlyReturn(i + 1);
        } else if (op === "fill" || op === "set" || op === "type") {
          if (tagOf(el) === "iframe") {
            let innerDoc = null;
            try {
              innerDoc = (el.contentDocument && el.contentDocument.documentElement) ? el.contentDocument : null;
            } catch (_) {
              innerDoc = null;
            }
            if (innerDoc) {
              const innerSel = "input:not([type='hidden']):not([disabled]), textarea:not([disabled]), select:not([disabled]), [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only']";
              const innerTarget = innerDoc.querySelector(innerSel);
              if (innerTarget) {
                innerTarget.focus({ preventScroll: true });
                await setNativeValue(innerTarget, stepValue ?? "", Boolean(s.append), writes, undefined, req.formTarget);
                continue;
              }
            }
            const measured = measureIframeCdpTarget(el);
            const eff = getEffectiveRect(el);
            if (req.cdpClick && (measured.inViewport || (eff.width >= 1 && eff.height >= 1))) {
              store.mutationSeq++;
              return makeCdpInputReturn(i + 1, {
                kind: "fill",
                x: measured.inViewport ? measured.x : Math.round((eff.left + eff.width * 0.5) * 100) / 100,
                y: measured.inViewport ? measured.y : Math.round((eff.top + eff.height * 0.5) * 100) / 100,
                needsScroll: !measured.inViewport,
                value: String(stepValue ?? ""),
                clear: !Boolean(s.append),
                frameSrc: measured.frameSrc,
                frameName: measured.frameName,
                frameTitle: measured.frameTitle,
                frameIndex: measured.frameIndex,
                uid: measured.uid,
                label: measured.label
              });
            }
            if (!s.optional) {
              errors.push(`step ${stepNum} (${op}): cannot fill cross-origin iframe ${getUid(el)} without CDP input support`);
            }
            continue;
          }
          if (tagOf(el) === "input" && String(el.type || "").toLowerCase() === "file") {
            const rawFiles = s.files || (stepValue !== undefined && stepValue !== null && String(stepValue).trim() !== "" ? stepValue : null);
            if (!rawFiles) {
              el.value = "";
              el.dispatchEvent(new Event("input", { bubbles: true }));
              el.dispatchEvent(new Event("change", { bubbles: true }));
              continue;
            }
            if (req.virtualMacro) throw new Error("File uploads must run through the host");
            if (el.disabled || el.matches?.(":disabled")) throw new Error("File input is disabled");
            pendingFile = true;
            const fUid = getUid(el);
            el.setAttribute("data-fmu-upload-uid", fUid);
            escalations.push({ step: stepNum, reason: "file_input", uid: fUid });
            continue;
          }
          await setNativeValue(el, stepValue ?? "", Boolean(s.append), writes, s.formField, req.formTarget, true);
        } else if (op === "select") {
          if (!el.options) throw new Error("Target is not a select field");
          await setNativeValue(el, stepValue ?? "", false, writes, s.formField, req.formTarget, true);
        }
      } catch (err) {
        // A submit-only batch may have no preceding fill to mark it as a form.
        if (err instanceof FormValidationError && !formBatch) throw err;
        if (req.stopOnTextError && op === "text") {
          errors.push(`step 1 (text): ${err.message || err}`);
          break;
        }
        if (req.guarded && (op === "eval" || op === "evaluate")) throw err;
        errors.push(`step ${stepNum} (${op}): ${err.message || err}`);
      }
    }

    if (req.formBatchId && !req.skipSnapshot && !req.moreFormSteps) pendingWrites.delete(st);
    if (!errors.length) checkWrites(writes);
    const execMs = +(performance.now() - tExecStart).toFixed(2);
    if (store.navigating) {
      return makeNavigatedEarlyReturn(steps.length);
    }
    if (req.skipSnapshot) {
      return {
        url: location.href,
        title: document.title,
        errors,
        evalOutputs,
        rawEvalValues,
        escalations,
        cursor: st.cursor,
        canvases: [],
        captcha: captchaHandoffPayload(),
        timings: { execMs, settleMs: 0, snapMs: 0, totalInPageMs: +(performance.now() - tBatchStart).toFixed(2) },
        lines: []
      };
    }

    let settleMs = 0;
    // Explicit predicates already wait for their result. Only settle a DOM snapshot.
    if ((!compact || errors.length) && (steps.length || req.hadPreSteps) && req.settle !== false) {
      const tSettle0 = performance.now();
      if (ranMacro) {
        // A virtual macro runs entirely in-page. Let its queued frame callbacks
        // publish their changes, bounding the wait on throttled background tabs.
        await new Promise(resolve => {
          const frame = requestAnimationFrame(() => { clearTimeout(timer); resolve(); });
          const timer = setTimeout(() => { cancelAnimationFrame(frame); resolve(); }, 60);
        });
      } else {
        await waitQuietDom();
      }
      if (!errors.length) checkWrites(writes);
      settleMs = +(performance.now() - tSettle0).toFixed(2);
    }
    if (store.navigating) {
      return makeNavigatedEarlyReturn(steps.length);
    }

    // Host-side uploads and deferred evaluations must finish before verification.
    let verdict = null;
    if (req.expect && !errors.length && !escalations.length && !(req.expect.js && store.strictCsp)) {
      const predicate = req.expect.js ? () => runInPageEval(req.expect.js) : null;
      verdict = await verify(req.expect, predicate);
    }
    if (compact && errors.length === 0 && verdict?.ok !== false) {
      return { verdict, url: location.href, title: document.title, errors, evalOutputs, rawEvalValues, escalations,
        cursor: st.cursor, lines: [], seq: store.mutationSeq, captcha: captchaHandoffPayload(),
        timings: { execMs, settleMs, snapMs: 0, totalInPageMs: +(performance.now() - tBatchStart).toFixed(2) } };
    }
    const tSnap0 = performance.now();
    const prevMap = st.lastLinesByUid;
    const prevCrc = st.lastCrc;
    st.preBatchLinesByUid = prevMap;
    st.preBatchCrc = prevCrc;
    const snap = collectSnapshot(query, 180, foldTables, fullPage, req.expectedViewportWidth ?? null);
    if (!query) {
      st.lastLinesByUid = snap.currentMap;
      st.lastCrc = snap.newCrc;
      st.lastSnapSeq = store.mutationSeq;
    }
    st.lastQuery = query;
    st.lastFoldTables = foldTables;
    st.lastFullPage = fullPage;

    const webMcpCatalog = buildWebMcpCatalog(4096, false);
    const webMcpTools = listWebMcpTools().map(t => t.name);

    let useDiff = !(compact && verdict?.ok === false) && !forceFull && !query && (hadBaseline || steps.length > 0 || req.hadPreSteps) && (req.diff === true || ((steps.length > 0 || req.hadPreSteps) && hadBaseline));
    let outLines = [];
    if (useDiff) {
      if (prevCrc === snap.newCrc) {
        outLines = [`= unchanged (crc=${snap.newCrc}, seq=${store.mutationSeq})`];
      } else {
        const delta = computeDiff(prevMap, snap.currentMap);
        if (delta.length === 0) {
          outLines = [`= unchanged (crc=${snap.newCrc}, seq=${store.mutationSeq})`];
        } else {
          let removedCount = 0;
          for (const uid of prevMap.keys()) {
            if (!snap.currentMap.has(uid)) removedCount++;
          }
          const majorRouteSwap = prevMap.size >= 8 && removedCount >= Math.ceil(prevMap.size * 0.75);
          if ((req.diff !== true || majorRouteSwap) && delta.length > 24 && delta.join("\n").length > snap.lines.join("\n").length) {
            outLines = snap.lines;
            useDiff = false;
          } else {
            outLines = delta;
          }
        }
      }
    } else {
      outLines = snap.lines;
    }
    const snapMs = +(performance.now() - tSnap0).toFixed(2);

    return {
      url: location.href,
      title: document.title,
      vw: window.innerWidth || 1280,
      vh: window.innerHeight || 800,
      crc: snap.newCrc,
      seq: store.mutationSeq,
      count: snap.totalCount,
      cursor: st.cursor,
      webMcpTools,
      webMcpCatalog: webMcpCatalog.changed && webMcpCatalog.count > 0 ? webMcpCatalog : null,
      canvases: snap.canvases || [],
      layoutIssues: snap.layoutIssues || [],
      verdict,
      useDiff,
      errors,
      evalOutputs,
      rawEvalValues,
      escalations,
      captcha: captchaHandoffPayload(),
      timings: { execMs, settleMs, snapMs, totalInPageMs: +(performance.now() - tBatchStart).toFixed(2) },
      lines: outLines
    };
  }

  function refreshAfterOcr(opts) {
    const agentId = String((opts && opts.agent) || "default");
    const st = getAgentState(agentId);
    if (opts && opts.ocrTargets) {
      registerOcrTargets(opts.ocrTargets);
    }
    const query = String((opts && opts.query) || "");
    const foldTables = (opts && opts.fullTable) !== true;
    const fullPage = Boolean(opts && opts.fullPage);
    const useDiff = Boolean(opts && opts.useDiff);
    const prevMap = st.preBatchLinesByUid || st.lastLinesByUid;
    const prevCrc = st.preBatchCrc || st.lastCrc;
    const snap = collectSnapshot(query, 180, foldTables, fullPage, (opts && opts.expectedViewportWidth) ?? null);
    if (!query) {
      st.lastLinesByUid = snap.currentMap;
      st.lastCrc = snap.newCrc;
      st.lastSnapSeq = store.mutationSeq;
    }
    let outLines = [];
    if (useDiff) {
      if (prevCrc === snap.newCrc) {
        outLines = [`= unchanged (crc=${snap.newCrc}, seq=${store.mutationSeq})`];
      } else {
        const delta = computeDiff(prevMap, snap.currentMap);
        outLines = delta.length > 0 ? delta : [`= unchanged (crc=${snap.newCrc}, seq=${store.mutationSeq})`];
      }
    } else {
      outLines = snap.lines;
    }
    return {
      crc: snap.newCrc,
      seq: store.mutationSeq,
      count: snap.totalCount,
      lines: outLines
    };
  }

  function deepElementFromPoint(x, y) {
    let hit = document.elementFromPoint(x, y);
    while (hit && hit.shadowRoot && typeof hit.shadowRoot.elementFromPoint === "function") {
      const inner = hit.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === hit) break;
      hit = inner;
    }
    return hit;
  }

  function isTrustedClickHit(el, hit) {
    if (!hit) return false;
    if (hit === el || (el.contains && el.contains(hit))) return true;
    if (tagOf(hit) === "label" && (hit.control === el || (el.id && hit.htmlFor === el.id))) return true;
    if (tagOf(hit) === "label" && el.control && (hit === el.control || (el.control.contains && el.control.contains(hit)))) return true;
    return false;
  }

  function resolveTrustedClickPoint(el) {
    if (!el || el.ownerDocument !== document || el.disabled) return null;
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (vw <= 0 || vh <= 0) return null;
    const rects = [];
    const eff = getEffectiveRect(el);
    if (eff.width >= 1 && eff.height >= 1) rects.push(eff);
    if (el.getClientRects) {
      for (const cr of el.getClientRects()) {
        if (cr.width >= 1 && cr.height >= 1) rects.push(cr);
      }
    }
    const ratios = [[0.5, 0.5], [0.5, 0.25], [0.5, 0.75], [0.25, 0.5], [0.75, 0.5]];
    for (const r of rects) {
      const clL = Math.max(0, r.left);
      const clT = Math.max(0, r.top);
      const clR = Math.min(vw - 1, r.right);
      const clB = Math.min(vh - 1, r.bottom);
      if (clR <= clL || clB <= clT) continue;
      for (const [rx, ry] of ratios) {
        const px = clL + (clR - clL) * rx;
        const py = clT + (clB - clT) * ry;
        if (isTrustedClickHit(el, deepElementFromPoint(px, py))) {
          return { x: px, y: py };
        }
      }
    }
    return null;
  }

  function scrollElIntoViewport(el) {
    if (!el) return;
    const scrollEl = (window.getComputedStyle(el).display === "contents" && el.firstElementChild) ? el.firstElementChild : el;
    if (typeof scrollEl.scrollIntoView === "function") {
      scrollEl.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    }
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    let r = getEffectiveRect(el);
    if (vw > 0 && vh > 0 && (r.left < 0 || r.right > vw || r.top < 0 || r.bottom > vh)) {
      let anc = el.parentElement;
      while (anc && anc !== document.documentElement && anc !== document.body) {
        const st = window.getComputedStyle(anc);
        if (anc.scrollWidth > anc.clientWidth && (st.overflowX === "auto" || st.overflowX === "scroll" || st.overflowX === "overlay")) {
          const ar = anc.getBoundingClientRect();
          const er = getEffectiveRect(el);
          if (er.left < ar.left || er.right > ar.right) {
            anc.scrollLeft += (er.left + er.width * 0.5) - (ar.left + ar.width * 0.5);
          }
        }
        if (anc.scrollHeight > anc.clientHeight && (st.overflowY === "auto" || st.overflowY === "scroll" || st.overflowY === "overlay")) {
          const ar = anc.getBoundingClientRect();
          const er = getEffectiveRect(el);
          if (er.top < ar.top || er.bottom > ar.bottom) {
            anc.scrollTop += (er.top + er.height * 0.5) - (ar.top + ar.height * 0.5);
          }
        }
        anc = anc.parentElement;
      }
      r = getEffectiveRect(el);
      if (r.left < 0 || r.right > vw || r.top < 0 || r.bottom > vh) {
        const dx = (r.right <= 0 || r.left >= vw) ? ((r.left + r.width * 0.5) - vw * 0.5) : 0;
        const dy = (r.bottom <= 0 || r.top >= vh) ? ((r.top + r.height * 0.5) - vh * 0.5) : 0;
        if (dx || dy) {
          window.scrollBy({ left: dx, top: dy, behavior: "instant" });
        }
      }
    }
  }

  function getIframeWindowIndex(el) {
    try {
      if (el && el.contentWindow) {
        for (let k = 0; k < window.length; k++) {
          if (window[k] === el.contentWindow) return k;
        }
      }
    } catch (_) {}
    return -1;
  }

  function resolveIframeSrc(el) {
    const raw = String((el && el.getAttribute && el.getAttribute("src")) || "").trim();
    if (!raw) return "";
    try {
      return new URL(raw, document.baseURI || location.href).href;
    } catch (_) {
      return String((el && el.src) || raw);
    }
  }

  function measureIframeCdpTarget(el) {
    scrollElIntoViewport(el);
    const eff = getEffectiveRect(el);
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    let pt = resolveTrustedClickPoint(el);
    if (!pt && eff.width >= 1 && eff.height >= 1 && vw > 0 && vh > 0) {
      const clL = Math.max(0, eff.left);
      const clT = Math.max(0, eff.top);
      const clR = Math.min(vw - 1, eff.right);
      const clB = Math.min(vh - 1, eff.bottom);
      if (clR > clL && clB > clT) {
        pt = { x: clL + (clR - clL) * 0.5, y: clT + (clB - clT) * 0.5 };
      }
    }
    return {
      inViewport: Boolean(pt),
      x: pt ? Math.round(pt.x * 100) / 100 : null,
      y: pt ? Math.round(pt.y * 100) / 100 : null,
      frameIndex: getIframeWindowIndex(el),
      frameSrc: resolveIframeSrc(el),
      frameName: String(el.getAttribute("name") || ""),
      frameTitle: String(el.getAttribute("title") || el.getAttribute("aria-label") || ""),
      uid: getUid(el),
      label: getLabel(el)
    };
  }

  function prepIframeTarget(spec) {
    let el = spec && spec.uid ? resolveEl(spec.uid) : null;
    if (!el || tagOf(el) !== "iframe") {
      const frames = queryAllDeep("iframe", document);
      const idx = spec && typeof spec.frameIndex === "number" ? spec.frameIndex : -1;
      if (idx >= 0) {
        for (const cand of frames) {
          if (getIframeWindowIndex(cand) === idx) { el = cand; break; }
        }
      }
      if (!el && spec) {
        const fSrc = String(spec.frameSrc || "").trim();
        const fName = String(spec.frameName || "").trim();
        const fTitle = String(spec.frameTitle || "").trim();
        el = frames.find(f => (fName && f.getAttribute("name") === fName) || (fTitle && (f.getAttribute("title") === fTitle || f.getAttribute("aria-label") === fTitle)))
          || (fSrc ? frames.find(f => resolveIframeSrc(f) === fSrc || String(f.getAttribute("src") || "").trim() === fSrc) : null)
          || null;
      }
    }
    if (!el || tagOf(el) !== "iframe") return null;
    return measureIframeCdpTarget(el);
  }

  // [3.3] Declarative SPA Store Action Bridge (Pinia/Vuex), Webpack module resolver, & React Fiber inspector
  async function spaTap(spec = {}) {
    const storeName = String(spec.store || "");
    const actionName = String(spec.action || "");
    const statePath = String(spec.statePath || spec.state || "");
    const args = Array.isArray(spec.args) ? spec.args : (spec.args !== undefined ? [spec.args] : []);
    const readPath = (obj, path) => {
      if (!path) return obj;
      return path.split(".").reduce((cur, k) => (cur && typeof cur === "object" ? cur[k] : undefined), obj);
    };
    const appEl = document.querySelector("#app, [data-v-app]") || document.body;
    const vueApp = appEl && appEl.__vue_app__;
    const pinia = (vueApp && vueApp.config && vueApp.config.globalProperties && vueApp.config.globalProperties.$pinia)
      || (vueApp && vueApp._context && vueApp._context.provides && Object.values(vueApp._context.provides).find(v => v && v._s instanceof Map));
    if (pinia && pinia._s instanceof Map) {
      const st = storeName ? pinia._s.get(storeName) : pinia._s.values().next().value;
      if (!st) return { ok: false, framework: "pinia", error: `Pinia store not found: ${storeName}` };
      if (actionName) {
        if (typeof st[actionName] !== "function") return { ok: false, framework: "pinia", error: `Action not found: ${actionName}` };
        const res = await st[actionName](...args);
        return { ok: true, framework: "pinia", store: storeName || st.$id, action: actionName, data: res !== undefined ? res : readPath(st.$state, statePath) };
      }
      return { ok: true, framework: "pinia", store: storeName || st.$id, data: readPath(st.$state || st, statePath) };
    }
    const vuex = (appEl && appEl.__vue__ && appEl.__vue__.$store)
      || (vueApp && vueApp.config && vueApp.config.globalProperties && vueApp.config.globalProperties.$store);
    if (vuex) {
      if (actionName) {
        const res = await vuex.dispatch(actionName, ...args);
        return { ok: true, framework: "vuex", action: actionName, data: res !== undefined ? res : readPath(vuex.state, statePath) };
      }
      const rootObj = spec.getter && vuex.getters ? vuex.getters[spec.getter] : readPath(vuex.state, statePath);
      return { ok: true, framework: "vuex", data: rootObj };
    }
    return { ok: false, error: "No Pinia or Vuex store detected on page" };
  }

  function findWebpackModule(spec = {}) {
    const prefix = String(spec.chunkPrefix || "webpackChunk");
    const exportKeys = Array.isArray(spec.exportKeys) ? spec.exportKeys.map(String) : [];
    const chunkKey = Object.keys(window).find(k => k.startsWith(prefix) && Array.isArray(window[k]));
    if (!chunkKey) return { ok: false, error: `No global array matching ${prefix}*` };
    let wpRequire = null;
    try {
      const id = "__fmu_wp_" + Date.now();
      window[chunkKey].push([[id], {}, (req) => { wpRequire = req; }]);
    } catch (err) {
      return { ok: false, error: String(err && err.message || err) };
    }
    if (!wpRequire || !wpRequire.c) return { ok: false, error: "Webpack module cache unavailable" };
    const matched = [];
    for (const [modId, mod] of Object.entries(wpRequire.c)) {
      const exp = mod && mod.exports;
      if (!exp || (typeof exp !== "object" && typeof exp !== "function")) continue;
      const keys = Object.keys(exp);
      if (exportKeys.length === 0 || exportKeys.every(k => k in exp || (exp.default && typeof exp.default === "object" && k in exp.default))) {
        matched.push({ id: modId, exports: keys.slice(0, 20) });
        if (matched.length >= 25) break;
      }
    }
    return { ok: true, chunk: chunkKey, matchedCount: matched.length, modules: matched };
  }

  // PICK_REACT_RENDERER skipping Next.js 16+ Turbopack RSC Flight renderer (ID 1 / Flight)
  function inspectReactFiber(spec = {}) {
    const maxDepth = Math.max(1, Math.min(20, Number(spec.maxDepth || 6)));
    const hook = window.__REACT_DEVTOOLS_GLOBAL_HOOK__;
    let rendererId = null;
    let roots = [];
    if (hook && hook.renderers && typeof hook.getFiberRoots === "function") {
      for (const [id, r] of hook.renderers.entries()) {
        const name = String((r && (r.rendererPackageName || r.bundleType)) || "").toLowerCase();
        if (id === 1 && name.includes("flight")) continue;
        const rset = hook.getFiberRoots(id);
        if (rset && rset.size > 0) {
          rendererId = id;
          roots = Array.from(rset).map(rt => rt.current).filter(Boolean);
          break;
        }
      }
    }
    if (roots.length === 0) {
      const rootEl = spec.selector ? document.querySelector(spec.selector) : (document.querySelector("#__next, #root, #app") || document.body);
      if (rootEl) {
        const fKey = Object.keys(rootEl).find(k => k.startsWith("__reactFiber$") || k.startsWith("__reactContainer$"));
        if (fKey && rootEl[fKey]) roots = [rootEl[fKey]];
      }
    }
    if (roots.length === 0) return { ok: false, error: "No React Fiber root detected" };
    const components = [];
    const pendingSuspense = [];
    const walk = (fiber, depth) => {
      if (!fiber || depth > maxDepth || components.length >= 120) return;
      const t = fiber.type;
      const name = typeof t === "function" ? (t.displayName || t.name || "Anonymous") : (typeof t === "object" && t ? (t.displayName || t.$$typeof?.toString() || "") : "");
      if (fiber.tag === 13) {
        const suspended = Boolean(fiber.memoizedState);
        if (suspended) pendingSuspense.push({ depth, fallback: Boolean(fiber.memoizedProps && fiber.memoizedProps.fallback) });
      }
      if (name && !name.startsWith("Symbol(")) {
        const propKeys = fiber.memoizedProps && typeof fiber.memoizedProps === "object" ? Object.keys(fiber.memoizedProps).filter(k => k !== "children").slice(0, 10) : [];
        components.push({ name, depth, propKeys });
      }
      walk(fiber.child, depth + 1);
      walk(fiber.sibling, depth);
    };
    for (const r of roots) walk(r, 0);
    return { ok: true, rendererId, componentCount: components.length, pendingSuspense, components };
  }

  // [4.8] Clean Readability-oriented article snapshot extractor
  function collectArticleSnapshot() {
    const main = document.querySelector("article, main, [role='main']") || document.body;
    const loc = window.location || {};
    return {
      url: String(loc.href || ""),
      title: document.title || "",
      html: main ? String(main.innerHTML || "").slice(0, 262144) : ""
    };
  }

  window.__fmu = {
    version: FMU_RUNTIME_VERSION,
    conditionWaits: true,
    annotate, clearAnnotations, visualBatch,
    formTargets: true,
    fieldIdentity, prepareAutofill,
    verify,
    executeBatch,
    inspectCaptchaChallenge,
    extractCaptchaSolveInfo,
    injectCaptchaToken,
    captchaClickTarget,
    collectSnapshot,
    collectArticleSnapshot,
    collectCanvasImages,
    resolveEl,
    prepIframeTarget,
    invokeWebMcp,
    listWebMcpTools,
    buildWebMcpCatalog,
    cancelWebMcpInvocation,
    listWebMcpInvocations,
    spaTap,
    findWebpackModule,
    inspectReactFiber,
    registerVirtualTools,
    registerOcrTargets,
    resolveOcrTarget,
    refreshAfterOcr,
    getAgentState,
    resetAgent
  };
  return true;
})();
"""
