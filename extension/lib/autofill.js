// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

// Pin the top frame in Chrome's isolated world before touching the page registry.
export async function topDocument(tabId, origin) {
  const [frame] = await chrome.scripting.executeScript({
    target: { tabId, frameIds: [0] },
    func: () => self.origin
  });
  if (frame?.frameId !== 0 || frame.result !== origin || !frame.documentId) {
    throw new Error("Autofill document or origin mismatch");
  }
  return frame.documentId;
}

export async function prepareAutofill(tabId, url, selector) {
  const origin = new URL(url).origin;
  const documentId = await topDocument(tabId, origin);
  const [frame] = await chrome.scripting.executeScript({
    target: { tabId, documentIds: [documentId] }, world: "MAIN",
    func: options => window.__fmu.prepareAutofill(options),
    args: [{ selector, chromeTabId: tabId, documentId }]
  });
  const plan = frame?.result;
  if (frame?.frameId !== 0 || frame.documentId !== documentId ||
      plan?.chromeTabId !== tabId || plan.documentId !== documentId || new URL(plan.url).origin !== origin) {
    throw new Error("Autofill tab, document or origin mismatch");
  }
  return { url: plan.url, rawEvalValues: [plan], errors: [], lines: [] };
}

// Runs synchronously in the document that owns FMU's WeakRef registry.
// Resolve the entire batch before writing. Never search by label or retarget.
function fillDocument(origin, token, targets, values) {
  const store = window.__fmuStore;
  if (window !== top || location.origin !== origin || !token ||
      store?.waitDocument !== token || store.navigating) return false;
  const nodes = [];
  for (const { uid, field, formField } of targets) {
    const el = store.uidToRef.get(uid)?.deref();
    if (!el?.isConnected || el.ownerDocument !== document || el.disabled || el.readOnly ||
        !el.getClientRects().length || el.getAttribute("role") === "button" ||
        el.matches(":disabled, [aria-disabled=true], [aria-hidden=true]") ||
        getComputedStyle(el).visibility !== "visible" || getComputedStyle(el).opacity === "0" ||
        !formField || window.__fmu.fieldIdentity(el) !== formField) return false;
    const isSelect = typeof HTMLSelectElement !== "undefined" && el instanceof HTMLSelectElement;
    if (!(el instanceof HTMLInputElement && ["text", "email", "tel", "number", "password", "url"].includes(el.type))
        && !((typeof HTMLTextAreaElement !== "undefined" && el instanceof HTMLTextAreaElement) || isSelect)) return false;
    if (field === "password" && (el.type !== "password" || el.autocomplete.includes("new-password"))) return false;
    if (field === "username" && !["email", "text", "tel"].includes(el.type) && !isSelect) return false;
    nodes.push({ el, field, isSelect });
  }
  if (!nodes.length || new Set(nodes.map(n => n.el)).size !== nodes.length) return false;
  if (!values) return true;
  if (values.length !== nodes.length) return false;
  store.autofilled ||= new WeakSet();
  for (const { el } of nodes) store.autofilled.add(el);
  const expectedValues = [];
  for (const [i, { el, field, isSelect }] of nodes.entries()) {
    if (isSelect) {
      const targetVal = String(values[i] ?? "");
      const opts = Array.from(el.options || []);
      const exactOpt = opts.find(o => o.value === targetVal);
      const ciOpt = exactOpt || opts.find(
        o => o.value.toLowerCase() === targetVal.toLowerCase()
          || String(o.text || "").trim().toLowerCase() === targetVal.toLowerCase()
      );
      if (ciOpt) {
        Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set.call(el, ciOpt.value);
        expectedValues.push(ciOpt.value);
      } else if (field === "username" && el.value) {
        // Pre-selected saved-username <select> (e.g. masked dropdown); keep current selection cleanly.
        expectedValues.push(el.value);
      } else {
        Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set.call(el, targetVal);
        expectedValues.push(targetVal);
      }
      continue;
    }
    const proto = el instanceof HTMLInputElement ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, values[i]);
    expectedValues.push(values[i]);
  }
  for (const { el } of nodes) {
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  return nodes.every(({ el }, i) => el.value === expectedValues[i]);
}

export async function handleAutofill({ tabId, origin, token, targets, documentId, values }) {
  try {
    const tab = await chrome.tabs.get(tabId);
    if (tab.id !== tabId || tab.pendingUrl || tab.discarded ||
        !/^https?:\/\//.test(tab.url) || new URL(tab.url).origin !== origin) return null;
    if (!documentId || (!values && await topDocument(tabId, origin) !== documentId)) return null;
    const [result] = await chrome.scripting.executeScript({
      target: { tabId, documentIds: [documentId] },
      world: "MAIN", func: fillDocument, args: [origin, token, targets, values || null]
    });
    if (result?.frameId !== 0 || result.documentId !== documentId || result.result !== true) return null;
    return { tabId, documentId, origin, filled: Boolean(values) };
  } catch {
    // Never forward page exceptions, Chrome errors or arguments.
    return null;
  }
}
