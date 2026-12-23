// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import { sendDebuggerCommand, evalInTab } from "./debugger.js";

export const UPLOAD_FILE_URL_ERR = 'upload failed: enable "Allow access to file URLs" for the fmu extension in chrome://extensions';

export function uploadFileUrlError(inlineSkipped) {
  return new Error(inlineSkipped ? `${UPLOAD_FILE_URL_ERR}, or fix the inline fallback: ${inlineSkipped}` : UPLOAD_FILE_URL_ERR);
}

export const NON_EXPR_STMT_RE = /^(?:const|let|var|if|for|while|do|switch|try|throw|return|break|continue|function|class|debugger)\b/;

export function scanJsTopLevel(rawCode) {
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

export function buildEvalCandidates(rawCode) {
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

export async function evalStepCodeOnTab(tabId, rawCode, macroDocument) {
  const candidates = buildEvalCandidates(rawCode);
  // Ask the renderer to parse each form without invoking it. A SyntaxError
  // from the invocation below may follow effects and must never trigger replay.
  let body = candidates.at(-1);
  for (const candidate of candidates.slice(0, -1)) {
    const probe = await sendDebuggerCommand(tabId, "Runtime.evaluate", {
      expression: `void (async () => {\n${candidate}\n})`,
      throwOnSideEffect: true
    });
    const error = probe.exceptionDetails;
    if (!error) {
      body = candidate;
      break;
    }
    if (error.exception?.className !== "SyntaxError") {
      throw new Error(error.exception?.description || error.text || "Could not parse eval");
    }
  }
  if (macroDocument) {
    body = `if (window.__fmuStore?.waitDocument !== ${JSON.stringify(macroDocument)}) throw new Error("Guarded macro interrupted by navigation");\n${body}`;
  }
  const expr = `(async () => {\n  const __fmuRun = async () => {\n${body}\n  };\n  const __rawVal = await __fmuRun();\n  const __val = typeof __rawVal === "function" ? await __rawVal() : __rawVal;\n  if (__val === undefined) return { __fmuEvalBox: true, hasValue: false, text: "", raw: null };\n  if (typeof __val === "string") return { __fmuEvalBox: true, hasValue: true, text: __val, raw: __val };\n  if (__val === null || typeof __val === "number" || typeof __val === "boolean") return { __fmuEvalBox: true, hasValue: true, text: String(__val), raw: __val };\n  if (typeof __val === "bigint") return { __fmuEvalBox: true, hasValue: true, text: String(__val), raw: String(__val) };\n  try {\n    const __seen = new WeakSet();\n    const __s = JSON.stringify(__val, (_k, v) => {\n      if (typeof v === "bigint") return String(v);\n      if (v && typeof v === "object") { if (__seen.has(v)) return "[Circular]"; __seen.add(v); }\n      return v;\n    });\n    if (__s !== undefined) return { __fmuEvalBox: true, hasValue: true, text: __s, raw: JSON.parse(__s) };\n  } catch (_) {}\n  const __fallback = String(__val);\n  return { __fmuEvalBox: true, hasValue: true, text: __fallback, raw: __fallback };\n})()`;
  const val = await evalInTab(tabId, expr, true);
  if (val && typeof val === "object" && val.__fmuEvalBox === true) {
    return val;
  }
  if (val === undefined) {
    return { __fmuEvalBox: true, hasValue: false, text: "", raw: null };
  }
  const txt = typeof val === "string" ? val : JSON.stringify(val);
  return { __fmuEvalBox: true, hasValue: true, text: txt, raw: val };
}

export function buildUploadCandidateSelectors(selector) {
  const rawSel = String(selector || "").trim();
  if (!rawSel) {
    throw new Error('upload failed: missing <input type="file"> selector; refusing to fall back to an unrelated input[type="file"]');
  }
  const candidateSelectors = [];
  if (rawSel.startsWith("[")) {
    candidateSelectors.push(`input[type='file']${rawSel}`);
  }
  candidateSelectors.push(rawSel);
  return { rawSel, candidateSelectors };
}

export const FIND_FILE_INPUT_DEEP_JS = `const __findFileInputDeep = (sels, root = document, depth = 0) => {
  if (!root || depth > 12) return null;
  for (const sel of sels) {
    try {
      const cand = root.querySelector ? root.querySelector(sel) : null;
      if (cand && cand.tagName === "INPUT" && String(cand.type || "").toLowerCase() === "file") {
        return cand;
      }
    } catch (_) {}
  }
  const ownSr = root.shadowRoot || root._sr || root._shadowRoot || root.__shadowRoot;
  if (ownSr && typeof ownSr.querySelector === "function") {
    const hit = __findFileInputDeep(sels, ownSr, depth + 1);
    if (hit) return hit;
  }
  const nodes = root.querySelectorAll ? root.querySelectorAll("*") : [];
  for (let i = 0; i < nodes.length; i++) {
    const n = nodes[i];
    const sr = n && (n.shadowRoot || n._sr || n._shadowRoot || n.__shadowRoot);
    if (sr && typeof sr.querySelector === "function") {
      const hit = __findFileInputDeep(sels, sr, depth + 1);
      if (hit) return hit;
    }
    if (n && n.tagName === "IFRAME") {
      try {
        const idoc = n.contentDocument;
        if (idoc) {
          const hit = __findFileInputDeep(sels, idoc, depth + 1);
          if (hit) return hit;
        }
      } catch (_) {}
    }
  }
  return null;
};`;

// Runs in the page. A change event can consume and remove the picker, or
// reject the selection and leave an empty picker in the form.
export async function confirmUpload(el, names, changed = false) {
  if (!changed) {
    if (el.files.length !== names.length) throw new Error("File selection failed");
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  await new Promise(resolve => setTimeout(resolve, 0));
  if (el.isConnected !== false && (el.matches?.(":disabled") || el.getAttribute?.("aria-invalid") === "true"
      || el.files.length !== names.length || names.some((name, i) => el.files[i].name !== name))) {
    throw new Error("File input rejected the upload");
  }
  return { found: true, fileCount: names.length, clearedByPage: el.files.length === 0 };
}

export async function injectInlineFilesOnTab(tabId, candidateSelectors, inlineFiles) {
  const expr = `((sels, items) => {
    ${FIND_FILE_INPUT_DEEP_JS}
    const el = __findFileInputDeep(sels);
    if (!el) return { found: false, fileCount: 0 };
    if (el.disabled || el.matches?.(":disabled")) throw new Error("File input is disabled");
    const dt = new DataTransfer();
    for (const item of items) {
      const bin = atob(String(item.dataB64 || ""));
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      dt.items.add(new File([bytes], String(item.name || "upload.bin"), {
        type: String(item.type || "application/octet-stream"),
        lastModified: Date.now()
      }));
    }
    el.files = dt.files;
    return (${confirmUpload})(el, Array.from(dt.files, f => f.name));
  })(${JSON.stringify(candidateSelectors)}, ${JSON.stringify(inlineFiles)})`;
  return await evalInTab(tabId, expr);
}

export async function setInputFilesOnTab(tabId, selector, files, inlineFiles = null, inlineSkipped = "") {
  const fileList = Array.isArray(files) ? files.map(String) : [String(files)];
  const { rawSel, candidateSelectors } = buildUploadCandidateSelectors(selector);
  const hasInline = Array.isArray(inlineFiles) && inlineFiles.length === fileList.length && inlineFiles.length > 0;

  if (
    fileList.length > 0
    && chrome.extension
    && typeof chrome.extension.isAllowedFileSchemeAccess === "function"
  ) {
    let allowed = true;
    try {
      allowed = await chrome.extension.isAllowedFileSchemeAccess();
    } catch (_) {
      allowed = true;
    }
    if (allowed === false) {
      if (hasInline) {
        const inlineRes = await injectInlineFilesOnTab(tabId, candidateSelectors, inlineFiles);
        if (inlineRes && inlineRes.found && inlineRes.fileCount === fileList.length) {
          return { ok: true, files: fileList, via: "inlineDataTransfer" };
        }
        if (inlineRes && !inlineRes.found) {
          throw new Error(`No <input type="file"> found matching ${rawSel}; refusing to fall back to an unrelated input[type="file"]`);
        }
      }
      throw uploadFileUrlError(inlineSkipped);
    }
  }
  const doc = await sendDebuggerCommand(tabId, "DOM.getDocument", { depth: 0 });
  const rootId = doc && doc.root ? doc.root.nodeId : 1;
  let nodeId = 0;
  let matchedSel = "";
  for (const cand of candidateSelectors) {
    try {
      const q = await sendDebuggerCommand(tabId, "DOM.querySelector", {
        nodeId: rootId,
        selector: cand
      });
      if (q && q.nodeId) {
        nodeId = q.nodeId;
        matchedSel = cand;
        break;
      }
    } catch (_) {
      continue;
    }
  }
  let deepObjectId = null;
  if (!nodeId) {
    try {
      const evalObj = await sendDebuggerCommand(tabId, "Runtime.evaluate", {
        expression: `((sels) => { ${FIND_FILE_INPUT_DEEP_JS} return __findFileInputDeep(sels); })(${JSON.stringify(candidateSelectors)})`,
        returnByValue: false
      });
      const objId = evalObj && evalObj.result && evalObj.result.objectId;
      if (objId) {
        deepObjectId = objId;
        const reqNode = await sendDebuggerCommand(tabId, "DOM.requestNode", { objectId: objId });
        if (reqNode && reqNode.nodeId) {
          nodeId = reqNode.nodeId;
          matchedSel = candidateSelectors[0] || rawSel;
        }
      }
    } catch (err) {
      console.warn("[fmu] deep file input lookup failed:", err && err.message ? err.message : err);
    }
  }
  if (!nodeId) {
    if (deepObjectId) {
      try { await sendDebuggerCommand(tabId, "Runtime.releaseObject", { objectId: deepObjectId }); } catch (err) { console.warn("[fmu] releaseObject failed:", err && err.message ? err.message : err); }
    }
    throw new Error(`No <input type="file"> found matching ${rawSel}; refusing to fall back to an unrelated input[type="file"]`);
  }
  const dispatchSels = matchedSel ? [matchedSel, ...candidateSelectors.filter(s => s !== matchedSel)] : candidateSelectors;
  const uploadStateKey = JSON.stringify(`__fmuUpload_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`);
  let checkRes;
  let assigned = false;
  try {
    // Keep the exact input alive even when a page removes it during the change event.
    await evalInTab(tabId, `(() => {
      ${FIND_FILE_INPUT_DEEP_JS}
      const el = __findFileInputDeep(${JSON.stringify(dispatchSels)});
      if (!el) return false;
      if (el.matches?.(":disabled")) throw new Error("File input is disabled");
      const state = { el, changed: false };
      state.onChange = () => { state.changed = true; };
      el.addEventListener("change", state.onChange, { once: true, capture: true });
      window[${uploadStateKey}] = state;
      return true;
    })()`, false);
    await sendDebuggerCommand(tabId, "DOM.setFileInputFiles", { nodeId, files: fileList });
    assigned = true;
  } finally {
    if (deepObjectId) {
      try { await sendDebuggerCommand(tabId, "Runtime.releaseObject", { objectId: deepObjectId }); } catch (err) { console.warn("[fmu] releaseObject failed:", err && err.message ? err.message : err); }
    }
    checkRes = await evalInTab(tabId, `(() => {
      const state = window[${uploadStateKey}];
      if (!state) return { found: false, fileCount: 0 };
      delete window[${uploadStateKey}];
      const { el, changed, onChange } = state;
      el.removeEventListener("change", onChange, true);
      if (!${assigned} || (!changed && !el.files.length)) return { found: true, fileCount: 0 };
      return (${confirmUpload})(el, ${JSON.stringify(fileList.map(path => path.split("/").pop()))}, changed);
    })()`);
  }
  if (
    fileList.length > 0
    && checkRes?.fileCount !== fileList.length
  ) {
    if (checkRes && typeof checkRes === "object" && checkRes.found === false) {
      throw new Error(`No <input type="file"> found matching ${rawSel}; refusing to fall back to an unrelated input[type="file"]`);
    }
    if (hasInline) {
      const inlineRes = await injectInlineFilesOnTab(tabId, [matchedSel, ...candidateSelectors], inlineFiles);
      if (inlineRes && inlineRes.found && inlineRes.fileCount === fileList.length) {
        return { ok: true, files: fileList, via: "inlineDataTransfer" };
      }
    }
    throw uploadFileUrlError(inlineSkipped);
  }
  return { ok: true, files: fileList, via: "cdpSetFileInputFiles", clearedByPage: checkRes?.clearedByPage };
}

export async function streamFilesViaHttpOnTab(tabId, selector, fileSpecs) {
  const { rawSel, candidateSelectors } = buildUploadCandidateSelectors(selector);
  if (!chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return { ok: false, unsupported: true, reason: "chrome.scripting unavailable" };
  }
  let execResults;
  try {
    execResults = await chrome.scripting.executeScript({
      target: { tabId },
      world: "ISOLATED",
      args: [candidateSelectors, Array.isArray(fileSpecs) ? fileSpecs : []],
      func: async (sels, specs) => {
        const findDeep = (selectors, root = document, depth = 0) => {
          if (!root || depth > 12) return null;
          for (const sel of selectors) {
            try {
              const cand = root.querySelector ? root.querySelector(sel) : null;
              if (cand && cand.tagName === "INPUT" && String(cand.type || "").toLowerCase() === "file") {
                return cand;
              }
            } catch (_) {
              continue;
            }
          }
          const ownSr = root.shadowRoot || root._sr || root._shadowRoot || root.__shadowRoot;
          if (ownSr && typeof ownSr.querySelector === "function") {
            const hit = findDeep(selectors, ownSr, depth + 1);
            if (hit) return hit;
          }
          const nodes = root.querySelectorAll ? root.querySelectorAll("*") : [];
          for (let i = 0; i < nodes.length; i++) {
            const n = nodes[i];
            const sr = n && (n.shadowRoot || n._sr || n._shadowRoot || n.__shadowRoot);
            if (sr && typeof sr.querySelector === "function") {
              const hit = findDeep(selectors, sr, depth + 1);
              if (hit) return hit;
            }
            if (n && n.tagName === "IFRAME") {
              try {
                const idoc = n.contentDocument;
                if (idoc) {
                  const hit = findDeep(selectors, idoc, depth + 1);
                  if (hit) return hit;
                }
              } catch (_) {
                continue;
              }
            }
          }
          return null;
        };
        const el = findDeep(sels);
        if (!el) return { found: false, fileCount: 0 };
        const dt = new DataTransfer();
        let totalBytes = 0;
        for (const spec of specs) {
          const ctrl = typeof AbortController === "function" ? new AbortController() : null;
          const hdrTimer = ctrl ? setTimeout(() => ctrl.abort(), 5000) : null;
          let resp;
          try {
            const fetchOpts = { cache: "no-store", mode: "cors" };
            if (ctrl) fetchOpts.signal = ctrl.signal;
            resp = await fetch(String(spec.url || ""), fetchOpts);
          } catch (fetchErr) {
            if (hdrTimer) clearTimeout(hdrTimer);
            return { found: true, fileCount: 0, fetchError: `fetch failed streaming ${spec.name || "upload.bin"}: ${(fetchErr && fetchErr.message) || fetchErr}` };
          }
          if (hdrTimer) clearTimeout(hdrTimer);
          if (!resp.ok) {
            return { found: true, fileCount: 0, fetchError: `HTTP ${resp.status} streaming ${spec.name || "upload.bin"}` };
          }
          const blob = await resp.blob();
          totalBytes += blob.size;
          dt.items.add(new File([blob], String(spec.name || "upload.bin"), {
            type: String(spec.type || "application/octet-stream"),
            lastModified: Date.now()
          }));
        }
        if (el.isConnected === false || el.disabled || el.matches?.(":disabled")) return { found: true, fileCount: 0 };
        el.files = dt.files;
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        await new Promise(resolve => setTimeout(resolve, 0));
        if (el.isConnected !== false && (el.matches?.(":disabled") || el.getAttribute?.("aria-invalid") === "true"
            || el.files.length !== specs.length || specs.some((spec, i) => el.files[i].name !== spec.name))) {
          return { found: true, fileCount: 0 };
        }
        return { found: true, fileCount: specs.length, totalBytes };
      }
    });
  } catch (err) {
    return { ok: false, unsupported: true, error: String((err && err.message) || err) };
  }
  const first = Array.isArray(execResults) && execResults[0] ? execResults[0].result : null;
  if (!first || typeof first !== "object") {
    return { ok: false, unsupported: true, error: "empty executeScript result" };
  }
  if (first.found === false) {
    throw new Error(`No <input type="file"> found matching ${rawSel}; refusing to fall back to an unrelated input[type="file"]`);
  }
  if (first.fetchError) {
    return { ok: false, unsupported: true, error: String(first.fetchError) };
  }
  if (first.fileCount !== fileSpecs.length) {
    return { ok: false, error: "File input rejected the upload" };
  }
  return { ok: true, fileCount: Number(first.fileCount), totalBytes: Number(first.totalBytes || 0), via: "httpStreamBlob" };
}
