// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import {
  attachedDebuggers,
  debuggerLastUsedAt,
  verifiedRendererTabs,
  IDLE_DEBUGGER_DETACH_MS,
  initializedRuntimeTabs,
  STRICT_CSP_HOSTS_KEY,
  strictCspHosts,
  attachingDebuggers,
  capturingNetworkTabs,
  cdpEventTabs,
  tabNavGenerations,
  recycleChecks,
  removedTabIds,
  fetchEnabledTabs,
  extState,
  BLOB_REVOKE_DEFER_SCRIPT,
  STEALTH_PATCH_JS,
  isAgentDownloadWindowActive,
  persistentStorage,
  isNavigationError,
  withTimeout,
  isDiscardedTab
} from "./state.js";

export function loadStrictCspHosts() {
  if (!extState.strictCspHostsLoaded) {
    const store = persistentStorage();
    extState.strictCspHostsLoaded = store
      ? store.get(STRICT_CSP_HOSTS_KEY).then(saved => {
          const list = (saved && saved[STRICT_CSP_HOSTS_KEY]) || [];
          if (Array.isArray(list)) {
            for (const host of list) {
              if (host) strictCspHosts.add(String(host));
            }
          }
        })
      : Promise.resolve();
  }
  return extState.strictCspHostsLoaded;
}

export async function rememberStrictCspHost(host) {
  if (!host) return;
  await loadStrictCspHosts();
  if (strictCspHosts.has(host)) return;
  strictCspHosts.add(host);
  if (strictCspHosts.size > 256) {
    const oldest = strictCspHosts.values().next().value;
    if (oldest) strictCspHosts.delete(oldest);
  }
  const store = persistentStorage();
  if (store) await store.set({ [STRICT_CSP_HOSTS_KEY]: Array.from(strictCspHosts) });
}

export async function detachDebugger(tabId) {
  if (!attachedDebuggers.delete(tabId)) return false;
  fetchEnabledTabs.delete(tabId);
  debuggerLastUsedAt.delete(tabId);
  verifiedRendererTabs.delete(tabId);
  try {
    await chrome.debugger.detach({ tabId });
    return true;
  } catch (err) {
    console.warn("[fmu] debugger detach skipped:", err && err.message ? err.message : err);
    return false;
  }
}

export async function detachIdleDebuggers(now = Date.now(), maxIdleMs = IDLE_DEBUGGER_DETACH_MS) {
  if (!chrome.debugger || typeof chrome.debugger.detach !== "function") return 0;
  let detached = 0;
  for (const tabId of Array.from(attachedDebuggers)) {
    if (tabId === extState.activeScreencastTabId || capturingNetworkTabs.has(tabId) || cdpEventTabs.has(tabId)) continue;
    const lastUsed = debuggerLastUsedAt.get(tabId) || 0;
    if (now - lastUsed < maxIdleMs) continue;
    if (await detachDebugger(tabId)) detached++;
  }
  return detached;
}

export async function enableFetchDownloadInterception(tabId) {
  if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN) return;
  if (!attachedDebuggers.has(tabId) || fetchEnabledTabs.has(tabId)) return;
  if (!chrome.debugger || typeof chrome.debugger.sendCommand !== "function") return;
  try {
    await chrome.debugger.sendCommand({ tabId }, "Fetch.enable", {
      patterns: [{ requestStage: "Response", resourceType: "Document" }]
    });
    fetchEnabledTabs.add(tabId);
  } catch (err) {
    console.warn("[fmu] Fetch.enable skipped:", err && err.message ? err.message : err);
  }
}

export async function disableAllFetchInterception() {
  if (!chrome.debugger || typeof chrome.debugger.sendCommand !== "function") {
    fetchEnabledTabs.clear();
    return;
  }
  for (const tid of Array.from(fetchEnabledTabs)) {
    fetchEnabledTabs.delete(tid);
    try {
      await chrome.debugger.sendCommand({ tabId: tid }, "Fetch.disable", {});
    } catch (err) {
      console.warn("[fmu] Fetch.disable skipped:", err && err.message ? err.message : err);
    }
  }
}

export async function waitForTabLoad(tabId, timeoutMs = 10000, expectedUrl = "", prevUrl = "") {
  if (!chrome.tabs || typeof chrome.tabs.get !== "function") return;
  const start = Date.now();
  const deadline = start + Math.max(500, timeoutMs);
  const wantRealUrl = Boolean(expectedUrl && expectedUrl !== "about:blank");
  let lastDomProbeAt = 0;
  let sawLoading = false;
  while (Date.now() < deadline) {
    try {
      const t = await chrome.tabs.get(tabId);
      if (!t) return;
      const curUrl = String(t.url || "");
      const pendingUrl = String(t.pendingUrl || "");
      const elapsed = Date.now() - start;
      if (t.status === "loading" || Boolean(pendingUrl)) {
        sawLoading = true;
      }
      const stillOnBlank = wantRealUrl && (!curUrl || curUrl === "about:blank");
      const stillOnPrevUrl = Boolean(prevUrl && curUrl === prevUrl && !sawLoading);
      if (t.status === "complete" && !pendingUrl) {
        if ((!stillOnBlank && !stillOnPrevUrl) || elapsed > 450) {
          return;
        }
      }
        if (
          !pendingUrl
          && curUrl
          && curUrl !== "about:blank"
          && !curUrl.startsWith("chrome://")
          && (!prevUrl || curUrl !== prevUrl || sawLoading || elapsed >= 400)
          && elapsed >= 350
          && Date.now() - lastDomProbeAt >= 150
          && chrome.debugger
          && typeof chrome.debugger.sendCommand === "function"
        ) {
          lastDomProbeAt = Date.now();
          try {
            await ensureDebuggerAndFocusEmulation(tabId);
            const rs = await chrome.debugger.sendCommand({ tabId }, "Runtime.evaluate", {
              expression: "(location.href !== 'about:blank' && (document.readyState === 'interactive' || document.readyState === 'complete') && Boolean(document.body && document.body.children && document.body.children.length > 0))",
              returnByValue: true
            });
            if (rs && rs.result && rs.result.value === true) {
              return;
            }
          } catch (err) {
            console.warn("[fmu] waitForTabLoad DOM probe skipped:", err && err.message ? err.message : err);
          }
        }
    } catch (_) {
      return;
    }
    await new Promise(r => setTimeout(r, 35));
  }
}

export async function waitForTabRemoved(tabId, timeoutMs = 400) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (removedTabIds.has(tabId)) return true;
    if (chrome.tabs && typeof chrome.tabs.get === "function") {
      try {
        const t = await chrome.tabs.get(tabId);
        if (!t) return true;
      } catch (_) {
        return true;
      }
    }
    await new Promise(r => setTimeout(r, 25));
  }
  return removedTabIds.has(tabId);
}

export async function ensureDebuggerAndFocusEmulation(tabId, recycle = null) {
  debuggerLastUsedAt.set(tabId, Date.now());
  if (attachedDebuggers.has(tabId)) return;
  const inflight = attachingDebuggers.get(tabId);
  if (inflight) return await inflight;
  const p = (async () => {
    try {
      await chrome.debugger.attach({ tabId }, "1.3");
      if (recycle) recycle.attached = true;
    } catch (err) {
      const msg = String((err && err.message) || err || "").toLowerCase();
      if (!msg.includes("already attached")) {
        throw err;
      }
    }
    attachedDebuggers.add(tabId);
    if (recycle && (recycle.abandoned || !recycle.owned())) {
      if (recycle.attached) await detachDebugger(tabId);
      return;
    }
    fetchEnabledTabs.delete(tabId);
    debuggerLastUsedAt.set(tabId, Date.now());
    const sendSafe = (method, params) =>
      chrome.debugger.sendCommand({ tabId }, method, params).catch(() => {});
    await Promise.allSettled([
      sendSafe("Emulation.setFocusEmulationEnabled", { enabled: true }),
      sendSafe("Page.setWebLifecycleState", { state: "active" }),
      sendSafe("Page.enable", {}),
      sendSafe("Page.addScriptToEvaluateOnNewDocument", { source: BLOB_REVOKE_DEFER_SCRIPT }),
      sendSafe("Page.addScriptToEvaluateOnNewDocument", { source: STEALTH_PATCH_JS }),
      sendSafe("Runtime.enable", {}),
      sendSafe("Runtime.addBinding", { name: "__fmuBlobCreated" }),
      sendSafe("Runtime.evaluate", { expression: BLOB_REVOKE_DEFER_SCRIPT, returnByValue: true }),
      sendSafe("Runtime.evaluate", { expression: STEALTH_PATCH_JS, returnByValue: true }),
      sendSafe("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: false, flatten: true }),
      sendSafe("Log.enable", {}),
      sendSafe("Network.enable", {
        maxPostDataSize: 0,
        maxResourceBufferSize: 0,
        maxTotalBufferSize: 0
      }),
      ...(isAgentDownloadWindowActive() ? [enableFetchDownloadInterception(tabId).catch(() => {})] : [])
    ]);
  })();
  attachingDebuggers.set(tabId, p);
  try {
    await p;
  } finally {
    if (attachingDebuggers.get(tabId) === p) attachingDebuggers.delete(tabId);
  }
}

export async function sendDebuggerCommand(tabId, method, commandParams = {}, expectedNavGen = null) {
  if (expectedNavGen !== null && tabNavGenerations.get(tabId) !== expectedNavGen) {
    const e = new Error("target document changed before debugger command");
    e.code = "TARGET_CHANGED";
    throw e;
  }
  await ensureDebuggerAndFocusEmulation(tabId);
  recycleChecks.get(tabId)?.();
  if (expectedNavGen !== null && tabNavGenerations.get(tabId) !== expectedNavGen) {
    const e = new Error("target document changed before debugger command");
    e.code = "TARGET_CHANGED";
    throw e;
  }
  try {
    return await chrome.debugger.sendCommand({ tabId }, method, commandParams);
  } catch (err) {
    const msg = String((err && err.message) || err || "").toLowerCase();
    if (expectedNavGen === null && (msg.includes("not attached") || msg.includes("detached"))) {
      attachedDebuggers.delete(tabId);
      // A rejected evaluation can lose its reply after the page has already applied its effects.
      if (method === "Runtime.evaluate" && commandParams.throwOnSideEffect !== true && commandParams.expression !== "1") {
        if (isNavigationError(err)) throw err;
        throw new Error(`Evaluation outcome is indeterminate after the debugger disconnected. ${err.message || err}`);
      }
      await ensureDebuggerAndFocusEmulation(tabId);
      recycleChecks.get(tabId)?.();
      return await chrome.debugger.sendCommand({ tabId }, method, commandParams);
    }
    throw err;
  }
}

export async function waitForNavigationSettlement(tabId, prevUrl = "", timeoutMs = 10000) {
  if (!chrome.tabs || typeof chrome.tabs.get !== "function") {
    await new Promise(r => setTimeout(r, 80));
    try { await ensureDebuggerAndFocusEmulation(tabId); } catch (err) { console.warn("[fmu] post-nav debugger attach skipped:", err && err.message ? err.message : err); }
    return { alive: true, url: "", title: "" };
  }
  const commitDeadline = Date.now() + 180;
  while (Date.now() < commitDeadline) {
    let t = null;
    try {
      t = await chrome.tabs.get(tabId);
    } catch (_) {
      return { alive: false, url: "", title: "" };
    }
    if (!t) return { alive: false, url: "", title: "" };
    const curUrl = String(t.url || "");
    const pendingUrl = String(t.pendingUrl || "");
    if (t.status === "loading" || pendingUrl || (prevUrl && curUrl && curUrl !== prevUrl)) {
      break;
    }
    await new Promise(r => setTimeout(r, 20));
  }
  await waitForTabLoad(tabId, timeoutMs, "", prevUrl);
  let finalTab = null;
  try {
    finalTab = await chrome.tabs.get(tabId);
  } catch (_) {
    return { alive: false, url: "", title: "" };
  }
  if (!finalTab) return { alive: false, url: "", title: "" };
  attachedDebuggers.delete(tabId);
  try { await ensureDebuggerAndFocusEmulation(tabId); } catch (err) { console.warn("[fmu] post-nav debugger reattach skipped:", err && err.message ? err.message : err); }
  return {
    alive: true,
    url: String(finalTab.url || finalTab.pendingUrl || ""),
    title: String(finalTab.title || "")
  };
}

export async function getLiveTabOrThrow(tabId) {
  if (!chrome.tabs || typeof chrome.tabs.get !== "function") {
    return null;
  }
  let curTab = null;
  try {
    curTab = await chrome.tabs.get(tabId);
  } catch (_) {
    curTab = null;
  }
  if (!curTab) {
    attachedDebuggers.delete(tabId);
    debuggerLastUsedAt.delete(tabId);
    verifiedRendererTabs.delete(tabId);
    initializedRuntimeTabs.delete(tabId);
    throw new Error(`Tab ${tabId} was closed or does not exist; call cua.listTabs() to see active tabs`);
  }
  const curUrl = String(curTab.url || curTab.pendingUrl || "");
  if (isDiscardedTab(curTab)) {
    attachedDebuggers.delete(tabId);
    debuggerLastUsedAt.delete(tabId);
    verifiedRendererTabs.delete(tabId);
    initializedRuntimeTabs.delete(tabId);
    throw new Error(
      `Tab ${tabId} (${curUrl || "about:blank"}) is discarded/unloaded by Chrome; reload it via tab.goto(${JSON.stringify(curUrl || "about:blank")}) or open a new tab`
    );
  }
  return curTab;
}

export async function ensureResponsiveTabDebugger(tabId, curTabUrl = "", timeoutMs = 3000) {
  const lastVerified = verifiedRendererTabs.get(tabId) || 0;
  if (attachedDebuggers.has(tabId) && (Date.now() - lastVerified) < 20000) return;
  try {
    await withTimeout(
      (async () => {
        await ensureDebuggerAndFocusEmulation(tabId);
        await evalInTab(tabId, "1", false);
      })(),
      timeoutMs,
      `Tab ${tabId} (${curTabUrl || "about:blank"}) is unresponsive (debugger/renderer timed out after ${timeoutMs}ms); reload or reopen the tab`
    );
    verifiedRendererTabs.set(tabId, Date.now());
  } catch (err) {
    if (isNavigationError(err)) return;
    // An interrupted recycle still owns the attachment it acquired.
    recycleChecks.get(tabId)?.();
    attachedDebuggers.delete(tabId);
    debuggerLastUsedAt.delete(tabId);
    verifiedRendererTabs.delete(tabId);
    initializedRuntimeTabs.delete(tabId);
    throw err;
  }
}

export async function evalInTab(tabId, expression, awaitPromise = true) {
  const res = await sendDebuggerCommand(tabId, "Runtime.evaluate", {
    expression,
    awaitPromise,
    returnByValue: true
  });
  verifiedRendererTabs.set(tabId, Date.now());
  if (res && res.exceptionDetails) {
    const exc = res.exceptionDetails.exception;
    const desc = (res.result && res.result.description) || (exc && exc.description) || res.exceptionDetails.text || "Runtime.evaluate error";
    throw new Error(desc);
  }
  return res && res.result ? res.result.value : undefined;
}
