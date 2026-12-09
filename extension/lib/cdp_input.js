// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import { tabNavGenerations, agentTabUrls, currentTabNavGeneration, hasUrlScheme } from "./state.js";
import { sendDebuggerCommand, evalInTab } from "./debugger.js";

export function fnv1a32(str) {
  let h = 0x811c9dc5;
  const s = String(str || "");
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

export function normalizeFieldValueForCheck(str) {
  return String(str || "").replace(/[\s\-/]+/g, "");
}

export const CDP_SPECIAL_KEYS = {
  backspace: ["Backspace", "Backspace", 8, null],
  tab: ["Tab", "Tab", 9, null],
  enter: ["Enter", "Enter", 13, "\r"],
  return: ["Enter", "Enter", 13, "\r"],
  escape: ["Escape", "Escape", 27, null],
  esc: ["Escape", "Escape", 27, null],
  space: [" ", "Space", 32, " "],
  end: ["End", "End", 35, null],
  home: ["Home", "Home", 36, null],
  arrowleft: ["ArrowLeft", "ArrowLeft", 37, null],
  left: ["ArrowLeft", "ArrowLeft", 37, null],
  arrowup: ["ArrowUp", "ArrowUp", 38, null],
  up: ["ArrowUp", "ArrowUp", 38, null],
  arrowright: ["ArrowRight", "ArrowRight", 39, null],
  right: ["ArrowRight", "ArrowRight", 39, null],
  arrowdown: ["ArrowDown", "ArrowDown", 40, null],
  down: ["ArrowDown", "ArrowDown", 40, null],
  delete: ["Delete", "Delete", 46, null],
  del: ["Delete", "Delete", 46, null]
};

export const CDP_CHAR_KEYS = {
  " ": ["Space", 32, false],
  "-": ["Minus", 189, false],
  "_": ["Minus", 189, true],
  "=": ["Equal", 187, false],
  "+": ["Equal", 187, true],
  "[": ["BracketLeft", 219, false],
  "{": ["BracketLeft", 219, true],
  "]": ["BracketRight", 221, false],
  "}": ["BracketRight", 221, true],
  "\\": ["Backslash", 220, false],
  "|": ["Backslash", 220, true],
  ";": ["Semicolon", 186, false],
  ":": ["Semicolon", 186, true],
  "'": ["Quote", 222, false],
  '"': ["Quote", 222, true],
  ",": ["Comma", 188, false],
  "<": ["Comma", 188, true],
  ".": ["Period", 190, false],
  ">": ["Period", 190, true],
  "/": ["Slash", 191, false],
  "?": ["Slash", 191, true],
  "`": ["Backquote", 192, false],
  "~": ["Backquote", 192, true],
  "!": ["Digit1", 49, true],
  "@": ["Digit2", 50, true],
  "#": ["Digit3", 51, true],
  "$": ["Digit4", 52, true],
  "%": ["Digit5", 53, true],
  "^": ["Digit6", 54, true],
  "&": ["Digit7", 55, true],
  "*": ["Digit8", 56, true],
  "(": ["Digit9", 57, true],
  ")": ["Digit0", 48, true]
};

export function isMacHost() {
  if (typeof navigator !== "undefined") {
    const plat = `${navigator.platform || ""} ${navigator.userAgent || ""}`;
    if (plat.trim()) return /Mac|Darwin/i.test(plat);
  }
  return typeof process !== "undefined" && process.platform === "darwin";
}

export function parseCdpKeySpec(rawKey) {
  const keyStr = String(rawKey || "Enter");
  let modifiers = 0;
  let main = keyStr;
  if (keyStr.length > 1 && keyStr.includes("+")) {
    const parts = keyStr.split("+").map(p => p.trim()).filter(Boolean);
    if (keyStr.endsWith("+") && parts.length > 0) parts.push("+");
    main = parts.length > 0 ? parts[parts.length - 1] : keyStr;
    for (let i = 0; i < parts.length - 1; i++) {
      const m = parts[i].toLowerCase();
      if (m === "alt" || m === "opt" || m === "option") modifiers |= 1;
      else if (m === "ctrl" || m === "control") modifiers |= 2;
      else if (m === "meta" || m === "cmd" || m === "command" || m === "super") modifiers |= 4;
      else if (m === "shift") modifiers |= 8;
      else if (m === "cmdorctrl") modifiers |= isMacHost() ? 4 : 2;
    }
  }
  const low = main.toLowerCase();
  let commands = [];
  if (Object.prototype.hasOwnProperty.call(CDP_SPECIAL_KEYS, low)) {
    const [keyVal, code, vk, txt] = CDP_SPECIAL_KEYS[low];
    if (modifiers === 0 && low === "backspace") commands = ["deleteBackward"];
    else if (modifiers === 0 && (low === "delete" || low === "del")) commands = ["deleteForward"];
    const noCmd = (modifiers & 7) === 0;
    return {
      key: keyVal,
      code,
      vk,
      modifiers,
      text: noCmd ? txt : null,
      unmodifiedText: noCmd ? txt : null,
      commands
    };
  }
  if (main.length === 1) {
    let ch = main;
    const chCode = ch.charCodeAt(0);
    let code = "";
    let vk = 0;
    if (ch >= "0" && ch <= "9") {
      code = `Digit${ch}`;
      vk = chCode;
    } else if (low >= "a" && low <= "z") {
      if (ch !== low) modifiers |= 8;
      else if ((modifiers & 8) !== 0) ch = ch.toUpperCase();
      code = `Key${ch.toUpperCase()}`;
      vk = ch.toUpperCase().charCodeAt(0);
      if ((modifiers & 6) !== 0 && (modifiers & 9) === 0 && low === "a") {
        commands = ["selectAll"];
      }
    } else if (Object.prototype.hasOwnProperty.call(CDP_CHAR_KEYS, ch)) {
      const [cName, cVk, needShift] = CDP_CHAR_KEYS[ch];
      code = cName;
      vk = cVk;
      if (needShift) modifiers |= 8;
    } else {
      vk = chCode < 128 ? ch.toUpperCase().charCodeAt(0) : 0;
    }
    const noCmd = (modifiers & 7) === 0;
    const txt = (noCmd && chCode >= 32) ? ch : null;
    const unmod = (noCmd && chCode >= 32) ? ((ch >= "A" && ch <= "Z") ? ch.toLowerCase() : ch) : null;
    return { key: ch, code, vk, modifiers, text: txt, unmodifiedText: unmod, commands };
  }
  return { key: main, code: main, vk: 0, modifiers, text: null, unmodifiedText: null, commands };
}

export function makeTargetChangedError(sentChars, totalChars) {
  const e = new Error(
    totalChars > 0
      ? `partial input aborted: target document changed after ${sentChars}/${totalChars} chars`
      : "input aborted: target document changed"
  );
  e.code = "TARGET_CHANGED";
  e.sentChars = sentChars;
  e.totalChars = totalChars;
  return e;
}

export async function dispatchCdpKey(tabId, rawKey, expectedNavGen = null) {
  const boundGen = expectedNavGen !== null ? expectedNavGen : currentTabNavGeneration(tabId);
  if (tabNavGenerations.get(tabId) !== boundGen) {
    throw makeTargetChangedError(0, 1);
  }
  const ks = parseCdpKeySpec(rawKey);
  const downParams = {
    type: "keyDown",
    key: ks.key,
    code: ks.code,
    windowsVirtualKeyCode: ks.vk,
    nativeVirtualKeyCode: ks.vk,
    modifiers: ks.modifiers
  };
  if (ks.text !== null) {
    downParams.text = ks.text;
    downParams.unmodifiedText = ks.unmodifiedText;
  }
  if (ks.commands && ks.commands.length > 0) {
    downParams.commands = ks.commands;
  }
  await sendDebuggerCommand(tabId, "Input.dispatchKeyEvent", downParams, boundGen);
  if (tabNavGenerations.get(tabId) !== boundGen) {
    return;
  }
  await sendDebuggerCommand(tabId, "Input.dispatchKeyEvent", {
    type: "keyUp",
    key: ks.key,
    code: ks.code,
    windowsVirtualKeyCode: ks.vk,
    nativeVirtualKeyCode: ks.vk,
    modifiers: ks.modifiers
  }, boundGen);
}

export async function dispatchCdpTextKeys(tabId, text, expectedNavGen = null) {
  const normalized = String(text || "").replace(/\r\n/g, "\n");
  const chars = Array.from(normalized);
  const totalChars = chars.length;
  const boundGen = expectedNavGen !== null ? expectedNavGen : currentTabNavGeneration(tabId);
  for (let i = 0; i < totalChars; i++) {
    if (tabNavGenerations.get(tabId) !== boundGen) {
      throw makeTargetChangedError(i, totalChars);
    }
    const ch = chars[i];
    const cp = ch.codePointAt(0);
    if (ch === "\n" || ch === "\r") {
      await dispatchCdpKey(tabId, "Enter", boundGen);
    } else if (cp >= 32 && cp <= 126) {
      const ks = parseCdpKeySpec(ch);
      await sendDebuggerCommand(tabId, "Input.dispatchKeyEvent", {
        type: "keyDown",
        key: ch,
        code: ks.code,
        windowsVirtualKeyCode: ks.vk,
        nativeVirtualKeyCode: ks.vk,
        modifiers: ks.modifiers,
        text: ch,
        unmodifiedText: (ch >= "A" && ch <= "Z") ? ch.toLowerCase() : ch
      }, boundGen);
      if (tabNavGenerations.get(tabId) !== boundGen) {
        if (i + 1 < totalChars) throw makeTargetChangedError(i + 1, totalChars);
        return;
      }
      await sendDebuggerCommand(tabId, "Input.dispatchKeyEvent", {
        type: "keyUp",
        key: ch,
        code: ks.code,
        windowsVirtualKeyCode: ks.vk,
        nativeVirtualKeyCode: ks.vk,
        modifiers: ks.modifiers
      }, boundGen);
    } else {
      await sendDebuggerCommand(tabId, "Input.insertText", { text: ch }, boundGen);
    }
    if (i + 1 < totalChars) {
      await new Promise(r => setTimeout(r, 5));
      if (tabNavGenerations.get(tabId) !== boundGen) {
        throw makeTargetChangedError(i + 1, totalChars);
      }
    }
  }
}

export async function probeAndPrepIframeInTab(tabId, opts) {
  if (!chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return { supported: false, matched: false };
  }
  const value = String((opts && opts.value) || "");
  const expNorm = normalizeFieldValueForCheck(value);
  const explicitDocumentId = (opts && typeof opts.documentId === "string" && opts.documentId.trim())
    ? opts.documentId.trim()
    : null;
  const explicitFrameId = (opts && opts.frameId !== undefined && opts.frameId !== null)
    ? Number(opts.frameId)
    : null;
  const wantFrameIndex = (opts && typeof opts.frameIndex === "number")
    ? opts.frameIndex
    : null;
  const requestedAction = String((opts && opts.action) || "verify");
  const hasExplicitTarget = Boolean(
    explicitDocumentId || (explicitFrameId !== null && !Number.isNaN(explicitFrameId))
  );
  let resolvedFrameSrc = String((opts && opts.frameSrc) || "").trim();
  if (resolvedFrameSrc && !hasUrlScheme(resolvedFrameSrc)) {
    let tabUrl = "";
    if (chrome.tabs && typeof chrome.tabs.get === "function") {
      try {
        const t = await chrome.tabs.get(tabId);
        if (t) tabUrl = String(t.url || t.pendingUrl || "").trim();
      } catch (_) {
        tabUrl = "";
      }
    }
    if (!tabUrl) {
      const remembered = agentTabUrls.get(Number(tabId));
      if (remembered && remembered.url) tabUrl = remembered.url;
    }
    if (tabUrl && hasUrlScheme(tabUrl)) {
      try {
        resolvedFrameSrc = new URL(resolvedFrameSrc, tabUrl).href;
      } catch (err) {
        console.warn("[fmu] invalid frameSrc URL:", err && err.message ? err.message : err);
      }
    }
  }
  const baseArg = {
    frameSrc: resolvedFrameSrc,
    frameName: String((opts && opts.frameName) || "").trim(),
    frameIndex: wantFrameIndex,
    explicitTarget: hasExplicitTarget,
    expectedHash: fnv1a32(value),
    expectedLen: value.length,
    expectedNormHash: fnv1a32(expNorm),
    expectedNormLen: expNorm.length
  };
  const frameFunc = (arg) => {
    if (window === window.top) return null;
    let frameIndex = -1;
    try {
      if (window.parent === window.top) {
        for (let k = 0; k < window.top.length; k++) {
          if (window.top[k] === window) { frameIndex = k; break; }
        }
      }
    } catch (_) {
      frameIndex = -1;
    }
    if (arg.frameName && window.name !== arg.frameName) {
      return null;
    }
    const curHref = String(location.href || "");
    const hasValidIndex = typeof arg.frameIndex === "number" && arg.frameIndex >= 0;
    let score = 0;
    if (arg.frameSrc) {
      if (curHref === arg.frameSrc) {
        score = 100 + (arg.frameName && window.name === arg.frameName ? 10 : 0);
      } else {
        try {
          const u1 = new URL(curHref);
          const u2 = new URL(arg.frameSrc);
          if (u1.origin === "null" || u2.origin === "null") {
            return null;
          }
          const p1 = u1.pathname.replace(/\/+$/, "") || "/";
          const p2 = u2.pathname.replace(/\/+$/, "") || "/";
          if (u1.origin === u2.origin && p1 === p2) {
            score = 80 + (arg.frameName && window.name === arg.frameName ? 10 : 0);
          } else {
            return null;
          }
        } catch (_) {
          return null;
        }
      }
    } else if (arg.frameName) {
      score = 60;
    } else if (hasValidIndex) {
      if (frameIndex !== arg.frameIndex) {
        return null;
      }
      score = 40;
    } else if (arg.explicitTarget) {
      score = 10;
    } else {
      return null;
    }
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
      try {
        const r = el.getBoundingClientRect();
        const st = window.getComputedStyle(el);
        return r.width > 0 && r.height > 0 && st.display !== "none" && st.visibility !== "hidden";
      } catch (_) {
        return true;
      }
    };
    const findFirstEditableDeep = (root) => {
      const sel = "input:not([type='hidden']):not([type='checkbox']):not([type='radio']):not([type='button']):not([type='submit']):not([type='reset']):not([type='file']):not([type='image']), textarea, [contenteditable='true'], [contenteditable=''], [contenteditable='plaintext-only']";
      const list = root.querySelectorAll ? Array.from(root.querySelectorAll(sel)) : [];
      let fallback = null;
      for (const cand of list) {
        if (isVisibleEditable(cand)) return cand;
        if (!fallback && isEditable(cand)) fallback = cand;
      }
      const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
      for (let i = 0; i < all.length; i++) {
        if (all[i].shadowRoot) {
          const inner = findFirstEditableDeep(all[i].shadowRoot);
          if (inner) {
            if (isVisibleEditable(inner)) return inner;
            if (!fallback) fallback = inner;
          }
        }
      }
      return fallback;
    };
    const getDeepActive = () => {
      let el = document.activeElement;
      while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
      return el;
    };
    const a = getDeepActive();
    const hasFocus = Boolean(document.hasFocus && document.hasFocus());
    const activeIsEditable = isEditable(a);
    const targetEl = activeIsEditable ? a : findFirstEditableDeep(document);
    if (!targetEl) {
      return { supported: true, matched: false, score, frameIndex, hasFocus, activeIsEditable };
    }
    const readVal = () => (
      "value" in targetEl && targetEl.value !== undefined && typeof targetEl.value === "string"
        ? targetEl.value
        : String(targetEl.innerText || targetEl.textContent || "")
    );
    if (arg.action === "probe") {
      return {
        supported: true,
        matched: true,
        score,
        frameIndex,
        hasFocus,
        activeIsEditable,
        curLen: readVal().length
      };
    }
    if (arg.action === "focus_and_select") {
      try { targetEl.focus({ preventScroll: true }); } catch (_) { targetEl.focus(); }
      if (targetEl.isConnected === false) {
        return {
          supported: true,
          matched: false,
          staleTarget: true,
          score,
          frameIndex,
          hasFocus: Boolean(document.hasFocus && document.hasFocus()),
          activeIsEditable: false,
          curLen: 0
        };
      }
      try {
        if (typeof targetEl.select === "function") {
          targetEl.select();
        } else if (window.getSelection && document.createRange) {
          const range = document.createRange();
          range.selectNodeContents(targetEl);
          const selObj = window.getSelection();
          if (selObj) { selObj.removeAllRanges(); selObj.addRange(range); }
        }
      } catch (err) {
        if (!(err instanceof DOMException)) throw err;
      }
      const postActive = getDeepActive();
      const stillFocused = targetEl.isConnected !== false && (!postActive || postActive === targetEl);
      return {
        supported: true,
        matched: stillFocused,
        staleTarget: !stillFocused,
        score,
        frameIndex,
        hasFocus: Boolean(document.hasFocus && document.hasFocus()),
        activeIsEditable: stillFocused && isEditable(targetEl),
        curLen: readVal().length
      };
    }
    if (arg.action === "force_clear") {
      try { targetEl.focus({ preventScroll: true }); } catch (_) { targetEl.focus(); }
      if (targetEl.isConnected === false) {
        return {
          supported: true,
          matched: false,
          staleTarget: true,
          score,
          frameIndex,
          hasFocus: Boolean(document.hasFocus && document.hasFocus()),
          activeIsEditable: false,
          curLen: 0
        };
      }
      const tag = (targetEl.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea") {
        const proto = tag === "textarea" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
        const desc = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
        try {
          if (desc && desc.set) desc.set.call(targetEl, "");
          else targetEl.value = "";
        } catch (_) { targetEl.value = ""; }
      } else {
        targetEl.textContent = "";
      }
      targetEl.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "deleteContentBackward", data: null }));
      targetEl.dispatchEvent(new Event("change", { bubbles: true }));
      return {
        supported: true,
        matched: true,
        score,
        frameIndex,
        hasFocus: Boolean(document.hasFocus && document.hasFocus()),
        activeIsEditable: isEditable(targetEl),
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
    const bulletMasked = normActual.length > 0 && /^[•*]+$/.test(normActual) && arg.expectedNormLen >= 8 && normActual.length === arg.expectedNormLen;
    return {
      supported: true,
      matched: true,
      score,
      frameIndex,
      hasFocus,
      activeIsEditable,
      curLen: actual.length,
      actualNormLen: normActual.length,
      verified: Boolean(exactMatch || normMatch || bulletMasked)
    };
  };

  const rankOf = (r) => [
    (wantFrameIndex !== null && r.frameIndex === wantFrameIndex) ? 1 : 0,
    Number(r.score || 0),
    (r.hasFocus && r.activeIsEditable) ? 1 : 0,
    r.hasFocus ? 1 : 0
  ];
  const compareRank = (a, b) => {
    for (let i = 0; i < a.length; i++) {
      if (a[i] !== b[i]) return a[i] - b[i];
    }
    return 0;
  };
  const pickUnambiguous = (results) => {
    let best = null;
    let bestRank = [-1, -1, -1, -1];
    let tieCount = 0;
    for (const fr of results || []) {
      const r = fr && fr.result;
      if (!r || !r.matched) continue;
      const candRank = rankOf(r);
      const cmp = best ? compareRank(candRank, bestRank) : 1;
      if (cmp > 0) {
        best = {
          ...r,
          frameId: fr.frameId,
          ...(typeof fr.documentId === "string" && fr.documentId ? { documentId: fr.documentId } : {})
        };
        bestRank = candRank;
        tieCount = 1;
      } else if (cmp === 0) {
        tieCount += 1;
      }
    }
    if (tieCount > 1) {
      return { supported: true, matched: false, ambiguous: true, candidates: tieCount };
    }
    return best || { supported: true, matched: false };
  };

  if (hasExplicitTarget) {
    const directTarget = explicitDocumentId
      ? { tabId, documentIds: [explicitDocumentId] }
      : { tabId, frameIds: [explicitFrameId] };
    let directResults = [];
    try {
      directResults = await chrome.scripting.executeScript({
        target: directTarget,
        args: [{ ...baseArg, action: requestedAction }],
        func: frameFunc
      });
    } catch (_) {
      return { supported: true, matched: false, staleDocument: Boolean(explicitDocumentId) };
    }
    const picked = pickUnambiguous(directResults);
    if (!picked.matched && explicitDocumentId && !picked.staleTarget) {
      return { ...picked, staleDocument: true };
    }
    return picked;
  }

  // Always run the allFrames pass as probe-only so multiple candidate frames are never mutated/focused.
  let probeResults = [];
  try {
    probeResults = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      args: [{ ...baseArg, action: "probe" }],
      func: frameFunc
    });
  } catch (_) {
    return { supported: false, matched: false };
  }
  const probeBest = pickUnambiguous(probeResults);
  if (!probeBest.matched || requestedAction === "probe") {
    return probeBest;
  }

  const singleTarget = probeBest.documentId
    ? { tabId, documentIds: [probeBest.documentId] }
    : (probeBest.frameId !== undefined && probeBest.frameId !== null
        ? { tabId, frameIds: [probeBest.frameId] }
        : null);
  if (!singleTarget) {
    return { supported: true, matched: false };
  }
  let actionResults = [];
  try {
    actionResults = await chrome.scripting.executeScript({
      target: singleTarget,
      args: [{ ...baseArg, action: requestedAction }],
      func: frameFunc
    });
  } catch (_) {
    return { supported: true, matched: false, staleDocument: true };
  }
  const actionRes = pickUnambiguous(actionResults);
  if (!actionRes.matched && !actionRes.staleTarget) {
    return { ...actionRes, staleDocument: true };
  }
  return actionRes;
}

export async function prepCdpIframeInTab(tabId, spec) {
  if (!spec || (!spec.uid && !spec.frameSrc && !spec.frameName && !spec.frameTitle && spec.frameIndex === undefined)) {
    return spec;
  }
  const uid = String(spec.uid || spec.label || "iframe");
  const querySpec = {
    uid: spec.uid || null,
    frameSrc: spec.frameSrc || "",
    frameName: spec.frameName || "",
    frameTitle: spec.frameTitle || "",
    frameIndex: typeof spec.frameIndex === "number" ? spec.frameIndex : -1
  };
  let prep = null;
  try {
    prep = await evalInTab(
      tabId,
      `(window.__fmu && typeof window.__fmu.prepIframeTarget === "function") ? window.__fmu.prepIframeTarget(${JSON.stringify(querySpec)}) : null`,
      false
    );
  } catch (_) {
    prep = null;
  }
  if (prep && typeof prep === "object") {
    if (prep.inViewport === false) {
      throw new Error(`cross-origin iframe ${uid} is outside visible viewport`);
    }
    const nextSpec = { ...spec };
    if (typeof prep.x === "number" && Number.isFinite(prep.x) && typeof prep.y === "number" && Number.isFinite(prep.y)) {
      nextSpec.x = prep.x;
      nextSpec.y = prep.y;
    }
    if (typeof prep.frameIndex === "number" && prep.frameIndex >= 0) {
      nextSpec.frameIndex = prep.frameIndex;
    }
    return nextSpec;
  }
  return spec;
}

export async function clearCdpFocusedInput(tabId, spec) {
  await dispatchCdpKey(tabId, isMacHost() ? "Meta+a" : "Control+a");
  await dispatchCdpKey(tabId, "Backspace");
  await dispatchCdpKey(tabId, "Delete");
  await new Promise(r => setTimeout(r, 20));
  const st = await probeAndPrepIframeInTab(tabId, { ...spec, action: "verify", value: "" });
  if (st.matched && Number(st.curLen || 0) > 0) {
    await probeAndPrepIframeInTab(tabId, { ...spec, action: "focus_and_select", value: "" });
    await dispatchCdpKey(tabId, "Backspace");
    await new Promise(r => setTimeout(r, 15));
    const st2 = await probeAndPrepIframeInTab(tabId, { ...spec, action: "verify", value: "" });
    if (st2.matched && Number(st2.curLen || 0) > 0) {
      await probeAndPrepIframeInTab(tabId, { ...spec, action: "force_clear", value: "" });
    }
  }
}

export async function dispatchCdpInput(tabId, spec) {
  const kind = String((spec && spec.kind) || "fill");
  const startGen = currentTabNavGeneration(tabId);
  if (kind === "key") {
    await dispatchCdpKey(tabId, String((spec && spec.key) || "Enter"), startGen);
    return;
  }
  if (kind === "type") {
    await dispatchCdpTextKeys(tabId, String((spec && spec.value) || ""), startGen);
    return;
  }
  const preppedSpec = await prepCdpIframeInTab(tabId, spec);
  const x = Number(preppedSpec.x);
  const y = Number(preppedSpec.y);
  const value = String(preppedSpec.value || "");
  const clear = preppedSpec.clear !== false;
  const uid = String(preppedSpec.uid || preppedSpec.label || "iframe");
  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x, y, button: "none" }, startGen);
  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", buttons: 1, clickCount: 1 }, startGen);
  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", buttons: 0, clickCount: 1 }, startGen);


  await new Promise(r => setTimeout(r, 30));
  const probeRes = await probeAndPrepIframeInTab(tabId, { ...preppedSpec, action: "probe", value: "" });
  const pinnedSpec = (probeRes && probeRes.matched)
    ? {
        ...preppedSpec,
        ...(probeRes.documentId ? { documentId: probeRes.documentId } : {}),
        ...(probeRes.frameId !== undefined && probeRes.frameId !== null ? { frameId: probeRes.frameId } : {})
      }
    : preppedSpec;
  if (!probeRes || !probeRes.ambiguous) {
    await probeAndPrepIframeInTab(tabId, { ...pinnedSpec, action: "focus_and_select", value: "" });
  }
  if (clear) {
    await clearCdpFocusedInput(tabId, pinnedSpec);
  }
  if (value) {
    await sendDebuggerCommand(tabId, "Input.insertText", { text: value }, startGen);
    await new Promise(r => setTimeout(r, 25));
  }
  let verifyRes = await probeAndPrepIframeInTab(tabId, { ...pinnedSpec, action: "verify", value });
  if (verifyRes.matched && !verifyRes.verified) {
    await probeAndPrepIframeInTab(tabId, { ...pinnedSpec, action: "focus_and_select", value: "" });
    await clearCdpFocusedInput(tabId, pinnedSpec);
    if (value) {
      await dispatchCdpTextKeys(tabId, value, startGen);
      await new Promise(r => setTimeout(r, 25));
    }
    verifyRes = await probeAndPrepIframeInTab(tabId, { ...pinnedSpec, action: "verify", value });
    if (verifyRes.matched && !verifyRes.verified) {
      const expLen = normalizeFieldValueForCheck(value).length;
      const actLen = Number(verifyRes.actualNormLen || 0);
      throw new Error(`cross-origin iframe verification failed for ${uid} (expected_len=${expLen}, actual_len=${actLen})`);
    }
  }
}

// Reads the cross-origin reCAPTCHA challenge bframe (prompt, tile image URLs,
// tile/verify/reload rects) and maps its geometry into top-level viewport
// coordinates so trusted clicks can target individual tiles.
export function fmuRecaptchaFrameProbe() {
  const vis = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.display !== "none" && cs.visibility !== "hidden";
  };
  if (window === window.top) {
    const f = Array.from(document.querySelectorAll("iframe")).find((el) => /\/recaptcha\/(api2|enterprise)\/bframe/.test(el.src || "") && vis(el));
    if (!f) return { top: true };
    const r = f.getBoundingClientRect();
    return { top: true, x: r.left + f.clientLeft, y: r.top + f.clientTop, w: f.clientWidth, h: f.clientHeight, sx: window.scrollX, sy: window.scrollY, dpr: window.devicePixelRatio || 1 };
  }
  if (!/\/recaptcha\/(api2|enterprise)\/bframe/.test(location.href)) return null;
  const center = (el) => {
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
  };
  const desc = document.querySelector(".rc-imageselect-desc-wrapper");
  const strong = document.querySelector(".rc-imageselect-desc-wrapper strong, #rc-imageselect strong");
  const tiles = Array.from(document.querySelectorAll("#rc-imageselect-target td"));
  const verify = document.getElementById("recaptcha-verify-button");
  const reload = document.getElementById("recaptcha-reload-button");
  const blocked = document.querySelector(".rc-doscaptcha-body");
  return {
    frame: true,
    imageselect: vis(document.getElementById("rc-imageselect")),
    title: desc ? desc.innerText : "",
    keyword: strong ? strong.innerText : "",
    imgs: tiles.map((td) => (td.querySelector("img") || {}).src || ""),
    tiles: tiles.map(center),
    selected: tiles.map((td) => td.classList.contains("rc-imageselect-tileselected")),
    verify: vis(verify) ? { ...center(verify), label: verify.innerText } : null,
    reload: vis(reload) ? center(reload) : null,
    errors: Array.from(document.querySelectorAll(".rc-imageselect-incorrect-response, .rc-imageselect-error-select-more, .rc-imageselect-error-dynamic-more, .rc-imageselect-error-select-something")).filter(vis).map((e) => e.className),
    blocked: vis(blocked) ? blocked.innerText.slice(0, 200) : "",
    vw: window.innerWidth,
    vh: window.innerHeight,
  };
}

export async function readRecaptchaChallengeFrame(tabId) {
  const results = await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: fmuRecaptchaFrameProbe });
  const top = (results.find((r) => r.result && r.result.top) || {}).result || {};
  const frame = (results.find((r) => r.result && r.result.frame) || {}).result || null;
  if (!frame || top.w === undefined) return { frame: null };
  const sx = frame.vw ? top.w / frame.vw : 1;
  const sy = frame.vh ? top.h / frame.vh : 1;
  const map = (p) => (p ? { ...p, x: top.x + p.x * sx, y: top.y + p.y * sy } : null);
  return {
    ...frame,
    tiles: frame.tiles.map(map),
    verify: map(frame.verify),
    reload: map(frame.reload),
    frameRect: { x: top.x, y: top.y, w: top.w, h: top.h, pageX: top.x + (top.sx || 0), pageY: top.y + (top.sy || 0), dpr: top.dpr || 1 },
  };
}

// Human-like trusted click for behavioral-analysis-sensitive targets (CAPTCHA
// checkboxes): random point in a small region, curved Bezier approach with
// ease-in-out velocity, hover dwell, natural press hold. Teleport clicks are
// the sharpest behavioral tell reCAPTCHA scores.
export function fmuHumanMousePath(x0, y0, x1, y1) {
  const dx = x1 - x0, dy = y1 - y0;
  const dist = Math.hypot(dx, dy);
  if (dist < 2) return [{ x: x1, y: y1, d: 0 }];
  let totalMs = 120 + 190 * Math.log2(dist / 28 + 1) + (Math.random() * 90 - 30);
  totalMs = Math.max(180, Math.min(900, totalMs));
  const steps = Math.max(6, Math.min(48, Math.round(totalMs / (9 + Math.random() * 4))));
  const nx = dist ? -dy / dist : 0, ny = dist ? dx / dist : 0;
  const bow = (Math.random() * 0.56 - 0.28) * dist;
  const a1 = 0.2 + Math.random() * 0.2, a2 = 0.55 + Math.random() * 0.3;
  const c1x = x0 + dx * a1 + nx * bow, c1y = y0 + dy * a1 + ny * bow;
  const bow2 = bow * (0.1 + Math.random() * 0.4);
  const c2x = x0 + dx * a2 - nx * bow2, c2y = y0 + dy * a2 - ny * bow2;
  const pts = [];
  let prevTe = 0;
  for (let i = 1; i <= steps; i++) {
    const t = i / steps;
    const te = t * t * (3 - 2 * t);
    const u = 1 - te;
    let bx = u*u*u*x0 + 3*u*u*te*c1x + 3*u*te*te*c2x + te*te*te*x1;
    let by = u*u*u*y0 + 3*u*u*te*c1y + 3*u*te*te*c2y + te*te*te*y1;
    const noise = (1 - te) * 1.6 + 0.25;
    bx += (Math.random() * 2 - 1) * noise;
    by += (Math.random() * 2 - 1) * noise;
    const delay = Math.max(4, (te - prevTe) * totalMs);
    prevTe = te;
    pts.push({ x: bx, y: by, d: delay });
  }
  pts[pts.length - 1] = { x: x1, y: y1, d: pts[pts.length - 1].d };
  return pts;
}

export const fmuLastMousePos = new Map();
export async function fmuMouseWander(tabId, tx, ty) {
  // Behavioral warmth: real users never teleport from page load straight onto
  // the checkbox. Wander a few short arcs over nearby page regions first,
  // like someone scanning the form, then pause as if reading.
  const moves = 2 + Math.floor(Math.random() * 2);
  let cx = Math.max(30, tx - 150 - Math.random() * 250);
  let cy = Math.max(40, ty - 180 - Math.random() * 120);
  for (let i = 0; i < moves; i++) {
    const wx = tx - 60 - Math.random() * 260;
    const wy = Math.max(50, ty - 120 + Math.random() * 140 - 130);
    const path = fmuHumanMousePath(cx, cy, Math.max(15, wx), wy);
    for (const pt of path) {
      if (pt.d > 0) await new Promise(r => setTimeout(r, pt.d));
      await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x: pt.x, y: pt.y, button: "none" });
    }
    cx = Math.max(15, wx); cy = wy;
    await new Promise(r => setTimeout(r, 120 + Math.random() * 380));
  }
  return { x: cx, y: cy };
}

export async function dispatchHumanizedClick(tabId, x, y, opts) {
  const warmth = !opts || opts.warmth !== false;
  const tx = x + (Math.random() * 7 - 3.5);
  const ty = y + (Math.random() * 5 - 2.5);
  let start = fmuLastMousePos.get(tabId);
  let x0, y0;
  if (start && Math.abs(start.x - tx) < 20 && Math.abs(start.y - ty) < 15) {
    x0 = tx - (90 + Math.random() * 170);
    y0 = ty - (60 + Math.random() * 120);
  } else if (start) {
    x0 = start.x; y0 = start.y;
  } else {
    x0 = tx - (110 + Math.random() * 210);
    y0 = ty - (70 + Math.random() * 130);
  }
  if (warmth) {
    const warm = await fmuMouseWander(tabId, tx, ty);
    x0 = warm.x; y0 = warm.y;
  }
  x0 = Math.max(2, x0); y0 = Math.max(2, y0);
  const path = fmuHumanMousePath(x0, y0, tx, ty);
  for (const pt of path) {
    if (pt.d > 0) await new Promise(r => setTimeout(r, pt.d));
    await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x: pt.x, y: pt.y, button: "none" });
  }
  fmuLastMousePos.set(tabId, { x: tx, y: ty });
  // hover dwell over the checkbox like a real hand settling (300-700ms)
  await new Promise(r => setTimeout(r, warmth ? 280 + Math.random() * 420 : 70 + Math.random() * 150));
  if (Math.random() < 0.6) {
    await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x: tx + (Math.random() * 1.6 - 0.8), y: ty + (Math.random() * 1.6 - 0.8), button: "none" });
    await new Promise(r => setTimeout(r, 30 + Math.random() * 80));
  }
  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mousePressed", x: tx, y: ty, button: "left", buttons: 1, clickCount: 1 });
  await new Promise(r => setTimeout(r, 55 + Math.random() * 75));
  // real hands drift a pixel or two between press and release
  const rx = tx + (Math.random() * 2.4 - 1.2);
  const ry = ty + (Math.random() * 2.0 - 1.0);
  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseReleased", x: rx, y: ry, button: "left", buttons: 0, clickCount: 1 });
}
