// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

// Runs synchronously in the document that owns FMU's WeakRef registry.
// Resolve the entire batch before writing. Never search by label or retarget.
function fillDocument(origin, token, targets, values) {
  const store = window.__fmuStore;
  if (window !== top || location.origin !== origin || !token ||
      store?.waitDocument !== token || store.navigating) return false;
  const nodes = [];
  for (const { uid, field } of targets) {
    const el = store.uidToRef.get(uid)?.deref();
    if (!el?.isConnected || el.ownerDocument !== document || el.disabled || el.readOnly ||
        !el.getClientRects().length || el.getAttribute("role") === "button") return false;
    if (!(el instanceof HTMLInputElement && ["text", "email", "tel", "number", "password", "url"].includes(el.type))
        && !(el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement)) return false;
    if (field === "password" && (el.type !== "password" || el.autocomplete.includes("new-password"))) return false;
    if (field === "username" && !["email", "text", "tel"].includes(el.type)) return false;
    nodes.push(el);
  }
  if (!nodes.length || new Set(nodes).size !== nodes.length) return false;
  if (!values) return true;
  if (values.length !== nodes.length) return false;
  store.autofilled ||= new WeakSet();
  for (const el of nodes) store.autofilled.add(el);
  for (const [i, el] of nodes.entries()) {
    const proto = el instanceof HTMLInputElement ? HTMLInputElement.prototype :
      el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLTextAreaElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, values[i]);
  }
  for (const el of nodes) {
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  return nodes.every((el, i) => el.value === values[i]);
}

export async function handleAutofill({ tabId, origin, token, targets, documentId, values }) {
  try {
    const tab = await chrome.tabs.get(tabId);
    if (tab.id !== tabId || tab.pendingUrl || tab.discarded ||
        !/^https?:\/\//.test(tab.url) || new URL(tab.url).origin !== origin) return null;
    // Browser-provided documentId binds both phases to the top document, even
    // across a same-origin reload. Check the real security origin in isolation.
    if (!values) {
      const [frame] = await chrome.scripting.executeScript({
        target: { tabId, frameIds: [0] },
        func: () => self.origin
      });
      if (frame?.frameId !== 0 || frame.result !== origin) return null;
      documentId = frame.documentId;
    }
    if (!documentId) return null;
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
