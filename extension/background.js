// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import {
  sessionTabs,
  recycledAliases,
  recycleChecks,
  attachedDebuggers,
  debuggerLastUsedAt,
  verifiedRendererTabs,
  initializedRuntimeTabs,
  pendingNetRequests,
  capturingNetworkTabs,
  cdpEventTabs,
  capturePendingRequests,
  removedTabIds,
  agentTabClaims,
  lastActiveTabByWindow,
  agentActionRestoreTab,
  fmuRestoringTabIds,
  fmuSuppressTouchUntil,
  fileChooserInterceptSeq,
  fmuGroupingUntil,
  pendingGroupChecks,
  inFlightRpcCounts,
  swStartedAt,
  agentTabUrls,
  tabExecutionContexts,
  tabChildSessions,
  fetchEnabledTabs,
  closingTabIds,
  navigatingTabIds,
  recentlyActivatedTabIds,
  pendingBridgeAcks,
  extState,
  BLOB_REVOKE_DEFER_SCRIPT,
  bumpTabNavGeneration,
  clearTabNavGeneration,
  isAgentDownloadWindowActive,
  pushBridgeEvent,
  markFmuGroupingTabs,
  fmuGroupingTarget,
  isTabInFlight,
  isNavigationError,
  formatExtensionInfo
} from "./lib/state.js";
import {
  detachIdleDebuggers,
  enableFetchDownloadInterception,
  disableAllFetchInterception,
  ensureDebuggerAndFocusEmulation,
  sendDebuggerCommand,
  getLiveTabOrThrow,
  ensureResponsiveTabDebugger,
  evalInTab
} from "./lib/debugger.js";
import { stopLiveScreencast, captureViewportPreview, clearPendingPreview } from "./lib/screencast.js";
import {
  emitTabDiagnostic,
  emitJsonEndpointHint,
  isReadGuardAllowedRequest,
  handleReadGuardFetchPaused,
  shouldCaptureNetworkCandidate,
  finalizeCapturedNetworkRequest,
  cleanupDnrSessionRules,
  handleBgFetch,
  handleBgFetchBatch
} from "./lib/network.js";
import { readRecaptchaChallengeFrame, dispatchHumanizedClick } from "./lib/cdp_input.js";
import { buildUploadCandidateSelectors, confirmUpload, FIND_FILE_INPUT_DEEP_JS, setInputFilesOnTab, streamFilesViaHttpOnTab } from "./lib/eval_upload.js";
import {
  loadAgentTabClaims,
  migrateTabId,
  saveAgentTabClaims,
  isAgentGroupId,
  claimTab,
  markUserTouch,
  touchAgentTab,
  releaseTabClaims,
  maybeAutoMuteTab,
  sweepAgentTabs,
  reapAgentTabs,
  restoreTabClaims
} from "./lib/tab_claims.js";
import {
  extractUrlOriginInfo,
  rememberAgentTabUrl,
  rememberAgentFrameUrl,
  rememberAgentBlobUrl,
  invalidateAgentBlobContextsForTab,
  clearAgentTabDownloadState,
  rememberClosedAgentTabUrl,
  rememberAgentNetworkUrl,
  rememberRecentPostUrl,
  setDownloadUiEnabled,
  beginAgentDownloadAction,
  endAgentDownloadAction,
  rejectAllPendingBridgeAcks,
  handleFetchRequestPaused,
  reconcileActiveAgentDownloads,
  registerDownloadListeners
} from "./lib/downloads.js";
import { handleAutofill } from "./lib/autofill.js";
import { handleExecuteBatch } from "./lib/execute_batch.js";
import {
  handleCreateBrowserTab,
  finishTabRecycle,
  checkRecycleTarget,
  handleNavigate,
  handleListTabs,
  handleGetTab,
  handleGetTabInfo,
  handleCloseTab,
  handleCloseAgentTabs,
  handleRetireOwner,
  handleSetCleanupPolicy,
  handleSetTabKeep,
  handleSetTabMuted,
  handleReopenTab,
  handleCloseTabGroup
} from "./lib/rpc_tabs.js";

registerDownloadListeners();

chrome.tabs.onReplaced?.addListener((addedTabId, removedTabId) => migrateTabId(removedTabId, addedTabId));

chrome.tabs.onRemoved.addListener(tabId => {
  removedTabIds.add(tabId);
  if (removedTabIds.size > 512) {
    const oldest = removedTabIds.values().next().value;
    if (oldest !== undefined) removedTabIds.delete(oldest);
  }
  const prevUrlInfo = agentTabUrls.get(Number(tabId));
  if (prevUrlInfo) rememberClosedAgentTabUrl(tabId, prevUrlInfo);
  debuggerLastUsedAt.delete(tabId);
  verifiedRendererTabs.delete(tabId);
  attachedDebuggers.delete(tabId);
  cdpEventTabs.delete(tabId);
  fetchEnabledTabs.delete(tabId);
  initializedRuntimeTabs.delete(tabId);
  agentTabUrls.delete(Number(tabId));
  tabExecutionContexts.delete(tabId);
  tabChildSessions.delete(tabId);
  clearAgentTabDownloadState(tabId);
  fmuGroupingUntil.delete(Number(tabId));
  pendingGroupChecks.delete(tabId);
  recentlyActivatedTabIds.delete(Number(tabId));
  fmuRestoringTabIds.delete(Number(tabId));
  fmuSuppressTouchUntil.delete(Number(tabId));
  fileChooserInterceptSeq.delete(Number(tabId));
  clearTabNavGeneration(tabId);
  recycledAliases.delete(tabId);
  for (const [sid, tid] of Array.from(sessionTabs.entries())) {
    if (tid === tabId) sessionTabs.delete(sid);
  }
  const netPrefix = `${tabId}:`;
  for (const key of Array.from(pendingNetRequests.keys())) {
    if (key.startsWith(netPrefix)) pendingNetRequests.delete(key);
  }
  if (extState.activeScreencastTabId === tabId || extState.desiredScreencastTabId === tabId) {
    void stopLiveScreencast(tabId);
  }
  clearPendingPreview(tabId);
  pushBridgeEvent({ type: "tabRemoved", tabId });
  return releaseTabClaims([tabId]);
});

function recordUserTouch(tabId, reason) {
  for (const sid of recycledAliases.get(tabId) || []) {
    if (sessionTabs.get(sid) === tabId) sessionTabs.delete(sid);
  }
  recycledAliases.delete(tabId);
  const claim = agentTabClaims.get(tabId);
  if (claim) {
    const ungrouped = reason === "ungrouped" && claim.opened;
    if (ungrouped) claim.opened = false;
    if (!markUserTouch(claim, reason) && !ungrouped) return;
    void saveAgentTabClaims();
  } else {
    // The daemon may still hold the claim after an extension reload.
    recentlyActivatedTabIds.set(tabId, { ...recentlyActivatedTabIds.get(tabId), activated: true });
  }
  pushBridgeEvent({
    type: "tabUserTouched", tabId, reason,
    touchKind: claim ? claim.touchKind : "human",
    userTouchedAt: claim ? claim.userTouchedAt : Date.now(),
    keepExpiresAt: claim ? claim.keepExpiresAt : 0
  });
}

if (chrome.tabs && chrome.tabs.onActivated && typeof chrome.tabs.onActivated.addListener === "function") {
  chrome.tabs.onActivated.addListener(activeInfo => {
    if (!activeInfo || activeInfo.tabId === undefined) return;
    const tid = Number(activeInfo.tabId);
    if (fmuRestoringTabIds.delete(tid)) {
      if (activeInfo.windowId !== undefined) lastActiveTabByWindow.set(activeInfo.windowId, tid);
      return;
    }
    const suppressUntil = fmuSuppressTouchUntil.get(tid) || 0;
    if (suppressUntil > Date.now()) {
      return;
    }
    if (suppressUntil > 0) fmuSuppressTouchUntil.delete(tid);
    if (activeInfo.windowId !== undefined) {
      lastActiveTabByWindow.set(activeInfo.windowId, tid);
    }
    void (async () => {
      await loadAgentTabClaims();
      recordUserTouch(tid, "activated");
    })();
  });
}

if (chrome.tabs && chrome.tabs.onCreated && typeof chrome.tabs.onCreated.addListener === "function") {
  chrome.tabs.onCreated.addListener(tab => {
    if (!tab || tab.id === undefined) return;
    removedTabIds.delete(tab.id);
    pendingGroupChecks.delete(tab.id);
    fmuGroupingUntil.delete(tab.id);
    const createdActive = Boolean(tab.active);
    // Tell the daemon before any async opener lookup. Keep local evidence for
    // disconnected creation and already in-flight restores until removal or an FMU open.
    recentlyActivatedTabIds.set(tab.id, { created: true });
    pushBridgeEvent({ type: "tabCreated", tabId: tab.id });
    const createdUrl = String(tab.pendingUrl || tab.url || "");
    const openerInFlight = tab.openerTabId !== undefined && isTabInFlight(tab.openerTabId);
    if (openerInFlight) {
      fmuSuppressTouchUntil.set(Number(tab.id), Date.now() + 1500);
    }
    void (async () => {
      await loadAgentTabClaims();
      // A cached claim can belong to the previous occupant if onRemoved was missed.
      if (recentlyActivatedTabIds.get(tab.id)?.created && agentTabClaims.delete(tab.id)) {
        void saveAgentTabClaims();
      }
      const openerClaim = tab.openerTabId !== undefined ? agentTabClaims.get(tab.openerTabId) : null;
      if (openerClaim && createdUrl) {
        const info = extractUrlOriginInfo(createdUrl);
        if (info.url && info.url !== "about:blank") {
          rememberClosedAgentTabUrl(tab.id, info);
        }
      }
      if (removedTabIds.has(tab.id) || agentTabClaims.has(tab.id)) return;
      const inAgentGroup = await isAgentGroupId(tab.groupId);
      if (openerClaim && openerClaim.userTouched) {
        if (inAgentGroup && !removedTabIds.has(tab.id)) {
          await claimTab(tab.id, "", false, "", { userTouched: true });
        }
        return;
      }
      let inheritedOwner = "";
      let inheritedAgent = "";
      let shouldClaim = false;
      let openerTab = null;
      if (tab.openerTabId !== undefined && chrome.tabs && typeof chrome.tabs.get === "function") {
        try { openerTab = await chrome.tabs.get(tab.openerTabId); } catch (_err) { openerTab = null; }
      }
      const fmuChild = Boolean(openerClaim && openerClaim.opened);
      if (fmuChild || openerInFlight) {
        inheritedOwner = (openerClaim && openerClaim.owner) || "";
        inheritedAgent = (openerClaim && openerClaim.agent) || "";
        shouldClaim = true;
      }
      if (shouldClaim && !removedTabIds.has(tab.id)) {
        const userForeground = createdActive || recentlyActivatedTabIds.get(tab.id)?.activated;
        if (userForeground && !openerInFlight && !fmuChild) {
          if (inAgentGroup) {
            await claimTab(tab.id, "", false, "", { userTouched: true });
          }
          return;
        }
        if (createdUrl) rememberAgentTabUrl(tab.id, createdUrl);
        const claim = await claimTab(
          tab.id,
          inheritedOwner,
          true,
          inheritedAgent,
          {
            ...(openerInFlight ? { userTouched: false } : (userForeground ? { userTouched: true } : {})),
            parentTabId: Number(tab.openerTabId) || 0
          }
        );
        if (agentTabClaims.get(tab.id) !== claim || removedTabIds.has(tab.id)) return;
        pushBridgeEvent({
          type: "tabClaimed", tabId: tab.id, windowId: tab.windowId, groupId: tab.groupId,
          url: createdUrl, ...claim
        });
        if (tab.audible) {
          void maybeAutoMuteTab(tab.id, tab);
        }
        if (openerInFlight && openerTab && !openerTab.active && !removedTabIds.has(tab.id)) {
          const openerWinId = openerTab.windowId;
          const restoreId = agentActionRestoreTab.get(openerWinId) || lastActiveTabByWindow.get(openerWinId);
          if (openerWinId !== undefined && tab.windowId !== openerWinId) {
            let moved = false;
            if (chrome.tabs && typeof chrome.tabs.move === "function") {
              try {
                await chrome.tabs.move(tab.id, { windowId: openerWinId, index: -1 });
                moved = true;
              } catch (_moveErr) {
                moved = false;
              }
            }
            if (!moved && chrome.windows && typeof chrome.windows.update === "function" && tab.windowId !== undefined) {
              try {
                await chrome.windows.update(tab.windowId, { focused: false });
              } catch (winErr) {
                console.debug("[fmu] popup unfocus skipped:", winErr && winErr.message ? winErr.message : winErr);
              }
            }
          }
          if (openerTab.groupId !== undefined && openerTab.groupId >= 0 && tab.groupId !== openerTab.groupId && chrome.tabs && typeof chrome.tabs.group === "function") {
            try {
              markFmuGroupingTabs([tab.id], openerTab.groupId);
              await chrome.tabs.group({ tabIds: [tab.id], groupId: openerTab.groupId });
            } catch (grpErr) {
              console.debug("[fmu] popup regroup skipped:", grpErr && grpErr.message ? grpErr.message : grpErr);
            }
          }
          if (createdActive && restoreId && restoreId !== tab.id && !removedTabIds.has(restoreId) && chrome.tabs && typeof chrome.tabs.update === "function") {
            try {
              fmuRestoringTabIds.add(Number(restoreId));
              await chrome.tabs.update(restoreId, { active: true });
            } catch (_) {
              fmuRestoringTabIds.delete(Number(restoreId));
            }
          }
        }
      }
    })();
  });
}

function scheduleReconnect(delayMs = 500) {
  if (extState.reconnectTimer) return;
  extState.reconnectTimer = setTimeout(() => {
    extState.reconnectTimer = null;
    if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN) {
      connectRelay();
    }
  }, delayMs);
}

chrome.alarms.create("fmu-keepalive", { periodInMinutes: 0.25 });
chrome.alarms.onAlarm.addListener(() => {
  if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN) {
    connectRelay();
  }
  void detachIdleDebuggers();
  void reconcileActiveAgentDownloads();
  const now = Date.now();
  if (extState.lastCleanupPolicy.mode !== "off" && now - swStartedAt >= 60000 && now - extState.lastAutoSweepAt >= 60000) {
    extState.lastAutoSweepAt = now;
    void sweepAgentTabs({ policy: extState.lastCleanupPolicy });
  }
});
if (chrome.runtime && chrome.runtime.onStartup) {
  chrome.runtime.onStartup.addListener(() => {
    setDownloadUiEnabled(true);
    connectRelay();
  });
}
if (chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(() => {
    setDownloadUiEnabled(true);
    connectRelay();
  });
}

if (chrome.debugger && chrome.debugger.onDetach) {
  chrome.debugger.onDetach.addListener((source) => {
    if (source.tabId) {
      attachedDebuggers.delete(source.tabId);
      fetchEnabledTabs.delete(source.tabId);
      tabExecutionContexts.delete(source.tabId);
      tabChildSessions.delete(source.tabId);
      invalidateAgentBlobContextsForTab(source.tabId);
      capturingNetworkTabs.delete(source.tabId);
      cdpEventTabs.delete(source.tabId);
      for (const k of Array.from(capturePendingRequests.keys())) {
        if (k.startsWith(`${source.tabId}:`)) capturePendingRequests.delete(k);
      }
      debuggerLastUsedAt.delete(source.tabId);
      verifiedRendererTabs.delete(source.tabId);
      initializedRuntimeTabs.delete(source.tabId);
      bumpTabNavGeneration(source.tabId);
      if (extState.activeScreencastTabId === source.tabId || extState.desiredScreencastTabId === source.tabId) {
        extState.screencastGeneration += 1;
        if (extState.activeScreencastTabId === source.tabId) extState.activeScreencastTabId = null;
        if (extState.desiredScreencastTabId === source.tabId) extState.desiredScreencastTabId = null;
        if (extState.screencastIdleTimer) {
          clearTimeout(extState.screencastIdleTimer);
          extState.screencastIdleTimer = null;
        }
      }
    }
  });
}

function onTabGroupChanged(tabId, groupId) {
  pendingGroupChecks.delete(tabId);
  const target = fmuGroupingTarget(tabId);
  if (target === groupId) return;
  if (groupId === -1) {
    recordUserTouch(tabId, "ungrouped");
    return;
  }
  // The event can precede the result of tabs.group for a newly created group.
  // Protect the tab immediately. Only the current move may settle its ownership.
  const check = target instanceof Promise
    ? target.catch(() => null).then(id => id === groupId || isAgentGroupId(groupId))
    : isAgentGroupId(groupId);
  const move = { tabId };
  pendingGroupChecks.set(tabId, move);
  void check.then(agentGroup => {
    if (pendingGroupChecks.get(move.tabId) !== move) return;
    pendingGroupChecks.delete(move.tabId);
    if (!agentGroup) recordUserTouch(move.tabId, "regrouped");
  });
}

if (chrome.tabs && chrome.tabs.onUpdated && typeof chrome.tabs.onUpdated.addListener === "function") {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
    if (changeInfo && changeInfo.url && (agentTabClaims.has(tabId) || agentTabUrls.has(Number(tabId)))) {
      rememberAgentTabUrl(tabId, changeInfo.url);
    }
    if (changeInfo && (changeInfo.status === "loading" || changeInfo.url)) {
      initializedRuntimeTabs.delete(tabId);
      bumpTabNavGeneration(tabId);
    }
    if (changeInfo && changeInfo.mutedInfo && changeInfo.mutedInfo.muted === false && changeInfo.mutedInfo.reason === "user") {
      void (async () => {
        await loadAgentTabClaims();
        const claim = agentTabClaims.get(tabId);
        recordUserTouch(tabId, "unmuted");
        if (claim) {
          if (!claim.allowAudio || claim.autoMuted) {
            claim.allowAudio = true;
            claim.autoMuted = false;
            await saveAgentTabClaims();
            pushBridgeEvent({ type: "tabUserUnmuted", tabId });
          }
        } else if (tab && (await isAgentGroupId(tab.groupId))) {
          await claimTab(tabId, "", false, "", { allowAudio: true, autoMuted: false });
          pushBridgeEvent({ type: "tabUserUnmuted", tabId });
        }
      })();
    }
    if (changeInfo && changeInfo.audible === true) {
      void maybeAutoMuteTab(tabId, tab || null);
    }
    if (changeInfo && changeInfo.pinned === true) {
      recordUserTouch(tabId, "pinned");
    }
    if (changeInfo && changeInfo.groupId !== undefined) onTabGroupChanged(tabId, changeInfo.groupId);
  });
}

if (chrome.debugger && chrome.debugger.onEvent && typeof chrome.debugger.onEvent.addListener === "function") {
  chrome.debugger.onEvent.addListener((source, method, params) => {
    if (!source || !source.tabId) return;
    const tabId = source.tabId;
    if (
      cdpEventTabs.has(tabId)
      && method !== "Page.screencastFrame"
      && method !== "Fetch.requestPaused"
    ) {
      pushBridgeEvent({ type: "cdpEvent", tabId, method, params: params || {} });
    }
    if (!params) return;
    if (method === "Fetch.requestPaused") {
      const capGuard = capturingNetworkTabs.get(tabId);
      if (capGuard && capGuard.readGuard && params.responseStatusCode === undefined) {
        void handleReadGuardFetchPaused(tabId, params);
        return;
      }
      handleFetchRequestPaused(tabId, params);
      return;
    }
    if (method === "Page.javascriptDialogOpening") {
      const dlgType = String(params.type || "").toLowerCase();
      if (dlgType === "beforeunload" && (closingTabIds.has(tabId) || navigatingTabIds.has(tabId))) {
        chrome.debugger.sendCommand({ tabId }, "Page.handleJavaScriptDialog", { accept: true }).catch(() => {});
      }
      return;
    }
    const childSessionId = source.sessionId ? String(source.sessionId) : null;
    if (method === "Target.attachedToTarget") {
      const sid = params.sessionId ? String(params.sessionId) : "";
      const tInfo = params.targetInfo || {};
      if (sid && (tInfo.type === "iframe" || tInfo.type === "page")) {
        let sessSet = tabChildSessions.get(tabId);
        if (!sessSet) {
          sessSet = new Set();
          tabChildSessions.set(tabId, sessSet);
        }
        sessSet.add(sid);
        if (tInfo.url) rememberAgentFrameUrl(tabId, tInfo.url);
        const childTarget = { tabId, sessionId: sid };
        const sendChild = (m, p) => chrome.debugger.sendCommand(childTarget, m, p).catch(() => {});
        void sendChild("Runtime.enable", {});
        void sendChild("Runtime.addBinding", { name: "__fmuBlobCreated" });
        void sendChild("Page.addScriptToEvaluateOnNewDocument", { source: BLOB_REVOKE_DEFER_SCRIPT });
        void sendChild("Runtime.evaluate", { expression: BLOB_REVOKE_DEFER_SCRIPT, returnByValue: true });
        void sendChild("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: false, flatten: true });
      }
      return;
    }
    if (method === "Target.detachedFromTarget") {
      const sid = params.sessionId ? String(params.sessionId) : "";
      const sessSet = tabChildSessions.get(tabId);
      if (sessSet && sid) sessSet.delete(sid);
      return;
    }
    if (method === "Runtime.bindingCalled" && params.name === "__fmuBlobCreated") {
      if (typeof params.payload === "string" && params.payload.startsWith("blob:")) {
        rememberAgentBlobUrl(tabId, params.payload, params.executionContextId, childSessionId);
      }
      return;
    }
    if (childSessionId) {
      // Child OOPIF target events: only inject blob hook on new contexts & track frame URLs;
      // never mutate top-level tab navGen / runtime init / network state.
      if (method === "Runtime.executionContextCreated") {
        const ctx = params.context;
        if (ctx && Number.isFinite(Number(ctx.id)) && ctx.auxData && ctx.auxData.isDefault === true && ctx.auxData.type !== "isolated") {
          chrome.debugger.sendCommand({ tabId, sessionId: childSessionId }, "Runtime.evaluate", {
            contextId: Number(ctx.id),
            expression: BLOB_REVOKE_DEFER_SCRIPT,
            returnByValue: true
          }).catch(() => {});
        }
      } else if (method === "Page.frameNavigated" && params.frame && params.frame.url) {
        rememberAgentFrameUrl(tabId, params.frame.url);
      }
      return;
    }
    if (method === "Runtime.executionContextCreated") {
      const ctx = params.context;
      if (ctx && Number.isFinite(Number(ctx.id)) && (!ctx.auxData || ctx.auxData.isDefault !== false)) {
        const ctxId = Number(ctx.id);
        let ctxSet = tabExecutionContexts.get(tabId);
        if (!ctxSet) {
          ctxSet = new Set();
          tabExecutionContexts.set(tabId, ctxSet);
        }
        ctxSet.add(ctxId);
        if (ctx.auxData && ctx.auxData.isDefault === true && ctx.auxData.type !== "isolated") {
          chrome.debugger.sendCommand({ tabId }, "Runtime.evaluate", {
            contextId: ctxId,
            expression: BLOB_REVOKE_DEFER_SCRIPT,
            returnByValue: true
          }).catch(() => {});
        }
      }
      return;
    }
    if (method === "Runtime.executionContextDestroyed") {
      const ctxSet = tabExecutionContexts.get(tabId);
      if (ctxSet && params.executionContextId !== undefined) {
        ctxSet.delete(Number(params.executionContextId));
      }
      return;
    }
    if (method === "Runtime.executionContextsCleared") {
      tabExecutionContexts.delete(tabId);
      return;
    }
    if (method === "Page.frameNavigated") {
      if (params.frame && params.frame.url) {
        if (!params.frame.parentId) {
          rememberAgentTabUrl(tabId, params.frame.url);
        } else {
          rememberAgentFrameUrl(tabId, params.frame.url);
        }
      }
      if (!params.frame || !params.frame.parentId) {
        initializedRuntimeTabs.delete(tabId);
        bumpTabNavGeneration(tabId);
      }
      return;
    }
    if (method === "Page.screencastFrame") {
      if (params.sessionId !== undefined) {
        chrome.debugger.sendCommand({ tabId }, "Page.screencastFrameAck", { sessionId: params.sessionId }).catch(() => {});
      }
      if (tabId !== extState.activeScreencastTabId) return;
      const now = Date.now();
      if (!params.data || now - extState.lastScreencastPushAt < 120) return;
      if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN) return;
      extState.lastScreencastPushAt = now;
      const meta = params.metadata || {};
      pushBridgeEvent({
        type: "screencastFrame",
        tabId,
        data: params.data,
        vw: Math.round(Number(meta.deviceWidth || 0)),
        vh: Math.round(Number(meta.deviceHeight || 0)),
        ts: now
      });
      return;
    }
    if (method === "Runtime.exceptionThrown") {
      const det = params.exceptionDetails || {};
      const exc = det.exception || {};
      const msg = String(exc.description || exc.value || det.text || "Uncaught exception").trim();
      emitTabDiagnostic(tabId, { kind: "pageerror", message: msg.slice(0, 500), url: String(det.url || "") });
      return;
    }
    if (method === "Runtime.consoleAPICalled" && params.type === "error") {
      const parts = (params.args || []).map(a => String(a.value !== undefined ? a.value : (a.description || ""))).filter(Boolean);
      const msg = parts.join(" ").trim();
      if (msg) emitTabDiagnostic(tabId, { kind: "console.error", message: msg.slice(0, 500), url: "" });
      return;
    }
    if (method === "Log.entryAdded" && params.entry && params.entry.level === "error") {
      const ent = params.entry;
      const u = String(ent.url || "");
      if (u.endsWith("/favicon.ico") || ent.source === "network") return;
      const msg = String(ent.text || "").trim();
      if (msg) emitTabDiagnostic(tabId, { kind: "console.error", message: msg.slice(0, 500), url: u });
      return;
    }
    if (method === "Network.requestWillBeSent" && params.requestId && params.request) {
      const rMethod = String(params.request.method || "GET").toUpperCase();
      const rUrl = String(params.request.url || "");
      if (rUrl) {
        rememberAgentNetworkUrl(tabId, rUrl);
      }
      if (params.redirectResponse && params.redirectResponse.url) {
        rememberAgentNetworkUrl(tabId, params.redirectResponse.url);
      }
      if (rMethod !== "GET" && rMethod !== "HEAD" && rUrl) {
        rememberRecentPostUrl(rUrl);
      }
      const rType = String(params.type || "");
      if (rType === "Document" || rType === "Fetch" || rType === "XHR") {
        if (pendingNetRequests.size > 250) {
          const oldest = pendingNetRequests.keys().next().value;
          if (oldest !== undefined) pendingNetRequests.delete(oldest);
        }
        pendingNetRequests.set(`${tabId}:${params.requestId}`, {
          method: rMethod,
          url: rUrl,
          type: rType,
          postData: typeof params.request.postData === "string" ? params.request.postData.slice(0, 8192) : null,
          docUrl: String(
            params.documentURL
            || (params.request && params.request.headers && (params.request.headers.Referer || params.request.headers.referer))
            || ""
          )
        });
      }
      if (capturingNetworkTabs.has(tabId) && shouldCaptureNetworkCandidate(rUrl, rMethod, rType)) {
        if (capturePendingRequests.size > 400) {
          const oldestCap = capturePendingRequests.keys().next().value;
          if (oldestCap !== undefined) capturePendingRequests.delete(oldestCap);
        }
        capturePendingRequests.set(`${tabId}:${params.requestId}`, {
          requestId: params.requestId,
          method: rMethod,
          url: rUrl,
          type: rType,
          requestHeaders: Object.assign({}, params.request.headers || {}),
          requestBody: typeof params.request.postData === "string" ? params.request.postData.slice(0, 65536) : null,
          status: 0,
          mimeType: "",
          ts: Date.now()
        });
      }
      return;
    }
    if (method === "Network.requestWillBeSentExtraInfo" && params.requestId && params.headers) {
      if (capturingNetworkTabs.has(tabId)) {
        const capRec = capturePendingRequests.get(`${tabId}:${params.requestId}`);
        if (capRec) {
          Object.assign(capRec.requestHeaders, params.headers);
        }
      }
      return;
    }
    if (method === "Network.responseReceived" && params.response) {
      const reqKey = `${tabId}:${params.requestId}`;
      const tracked = pendingNetRequests.get(reqKey);
      pendingNetRequests.delete(reqKey);
      const rType = String(params.type || (tracked && tracked.type) || "");
      const status = Number(params.response.status || 0);
      const u = String(params.response.url || (tracked && tracked.url) || "");
      const mimeType = String(params.response.mimeType || "");
      const verb = (tracked && tracked.method) || "GET";
      if (u) {
        rememberAgentNetworkUrl(tabId, u);
      }
      if (status === 200 && (rType === "Fetch" || rType === "XHR") && mimeType.toLowerCase().includes("json") && u.startsWith("http")) {
        const pageUrl = String((tracked && tracked.docUrl) || agentTabUrls.get(Number(tabId)) || "");
        if (verb === "GET") {
          emitJsonEndpointHint(tabId, u, verb, status, mimeType, pageUrl);
        } else if (verb === "POST" && tracked && isReadGuardAllowedRequest(verb, tracked.postData)) {
          emitJsonEndpointHint(tabId, u, verb, status, mimeType, pageUrl, { requestBody: tracked.postData });
        }
      }
      if (capturingNetworkTabs.has(tabId)) {
        const capRec = capturePendingRequests.get(reqKey);
        if (capRec) {
          capRec.status = status;
          capRec.mimeType = mimeType;
          if (u) capRec.url = u;
        }
      }
      if (status >= 400 && (rType === "Document" || rType === "Fetch" || rType === "XHR") && !u.endsWith("/favicon.ico")) {
        emitTabDiagnostic(tabId, { kind: "http", status, url: u, message: `${status} ${verb} ${u}`.slice(0, 500) });
      }
      return;
    }
    if (method === "Network.loadingFinished" && params.requestId) {
      const reqKey = `${tabId}:${params.requestId}`;
      if (capturingNetworkTabs.has(tabId) && capturePendingRequests.has(reqKey)) {
        void finalizeCapturedNetworkRequest(tabId, reqKey);
      }
      return;
    }
    if (method === "Network.loadingFailed" && params.requestId) {
      const reqKey = `${tabId}:${params.requestId}`;
      const tracked = pendingNetRequests.get(reqKey);
      pendingNetRequests.delete(reqKey);
      capturePendingRequests.delete(reqKey);
      const errText = String(params.errorText || "failed");
      if (tracked && !params.canceled && errText !== "net::ERR_ABORTED" && !tracked.url.endsWith("/favicon.ico")) {
        emitTabDiagnostic(tabId, {
          kind: "network",
          url: tracked.url,
          message: `${tracked.method} ${tracked.url} (${errText})`.slice(0, 500)
        });
      }
    }
  });
}

const PASSIVE_RPC_METHODS = new Set([
  "ping",
  "listTabs",
  "sweepTabs",
  "setTabKeep",
  "setTabMuted",
  "setCleanupPolicy",
  "reopenTab",
  "closeTab",
  "finishTabRecycle",
  "closeAgentTabs",
  "retireOwner",
  "reapAgentTabs",
  "restoreTabClaims",
  "closeTabGroup",
  "listExtensions",
  "setExtensionEnabled",
  "reloadExtension"
]);

async function handleRpc(msg, nestedRecycle = false, requireCurrent = null) {
  let { id, method, params = {} } = msg;
  const rawRpcTid = params && (params.tabId !== undefined ? params.tabId : params.chromeTabId);
  if (params?.recycleGuard) {
    const { recycleGuard, ...payload } = params;
    params = payload;
    requireCurrent = () => checkRecycleTarget(rawRpcTid, recycleGuard);
  }
  if (requireCurrent) {
    if (recycleChecks.has(rawRpcTid)) return { id, error: "Tab reuse interrupted: another request in progress" };
    recycleChecks.set(rawRpcTid, requireCurrent);
  }
  // The enclosing recycle already tracks this batch's activity and in-flight tab.
  const rpcTabId = (!nestedRecycle && !PASSIVE_RPC_METHODS.has(method) && rawRpcTid !== undefined && rawRpcTid !== null && !Number.isNaN(Number(rawRpcTid)))
    ? Number(rawRpcTid)
    : null;
  if (rpcTabId !== null) inFlightRpcCounts.set(rpcTabId, (inFlightRpcCounts.get(rpcTabId) || 0) + 1);
  try {
    requireCurrent?.();
    if (rpcTabId !== null) touchAgentTab(rpcTabId);
    if (method === "ping") {
      let allowFileSchemeAccess = null;
      if (chrome.extension && typeof chrome.extension.isAllowedFileSchemeAccess === "function") {
        try { allowFileSchemeAccess = Boolean(await chrome.extension.isAllowedFileSchemeAccess()); } catch (_) { allowFileSchemeAccess = null; }
      }
      return { id, result: { pong: true, attachedTabs: Array.from(attachedDebuggers), allowFileSchemeAccess } };
    }
    if (method === "uploadFilesStream") {
      const { tabId, selector = "", files = [] } = params;
      const res = await streamFilesViaHttpOnTab(tabId, selector, files);
      return { id, result: res };
    }
    if (method === "uploadFileChunk") {
      const { tabId, uploadId, stage, name = "upload.bin", type = "application/octet-stream", dataB64 = "", selector = "" } = params;
      await ensureDebuggerAndFocusEmulation(tabId);
      if (stage === "begin") {
        await evalInTab(
          tabId,
          `(() => { window.__fmuChunkedUploads = window.__fmuChunkedUploads || Object.create(null); window.__fmuChunkedUploads[${JSON.stringify(String(uploadId))}] = { files: [] }; return true; })()`,
          false
        );
        return { id, result: { ok: true } };
      }
      if (stage === "fileStart") {
        await evalInTab(
          tabId,
          `(() => { const st = window.__fmuChunkedUploads && window.__fmuChunkedUploads[${JSON.stringify(String(uploadId))}]; if (!st) return false; st.files.push({ name: ${JSON.stringify(String(name))}, type: ${JSON.stringify(String(type))}, blobs: [] }); return true; })()`,
          false
        );
        return { id, result: { ok: true } };
      }
      if (stage === "chunk") {
        await evalInTab(
          tabId,
          `(() => {
            const st = window.__fmuChunkedUploads && window.__fmuChunkedUploads[${JSON.stringify(String(uploadId))}];
            if (!st || !st.files.length) return false;
            const bin = atob(${JSON.stringify(String(dataB64))});
            const bytes = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
            const cur = st.files[st.files.length - 1];
            cur.blobs.push(new Blob([bytes]));
            if (cur.blobs.length >= 16) {
              cur.blobs = [new Blob(cur.blobs)];
            }
            return true;
          })()`,
          false
        );
        return { id, result: { ok: true } };
      }
      if (stage === "abort") {
        try {
          await evalInTab(
            tabId,
            `(() => { if (window.__fmuChunkedUploads) delete window.__fmuChunkedUploads[${JSON.stringify(String(uploadId))}]; return true; })()`,
            false
          );
        } catch (err) {
          console.warn("[fmu] chunked upload abort cleanup skipped:", err && err.message ? err.message : err);
        }
        return { id, result: { ok: true } };
      }
      if (stage === "commit") {
        const { rawSel, candidateSelectors } = buildUploadCandidateSelectors(selector);
        const commitRes = await evalInTab(
          tabId,
          `((sels, uid) => {
            const st = window.__fmuChunkedUploads && window.__fmuChunkedUploads[uid];
            if (window.__fmuChunkedUploads) delete window.__fmuChunkedUploads[uid];
            if (!st) return { found: false, fileCount: 0 };
            ${FIND_FILE_INPUT_DEEP_JS}
            const el = __findFileInputDeep(sels);
            if (!el) return { found: false, fileCount: 0 };
            if (el.disabled || el.matches?.(":disabled")) throw new Error("File input is disabled");
            const dt = new DataTransfer();
            for (const f of st.files) {
              dt.items.add(new File(f.blobs, f.name, { type: f.type, lastModified: Date.now() }));
            }
            el.files = dt.files;
            return (${confirmUpload})(el, st.files.map(f => f.name));
          })(${JSON.stringify(candidateSelectors)}, ${JSON.stringify(String(uploadId))})`
        );
        if (!commitRes || !commitRes.found || Number(commitRes.fileCount || 0) === 0) {
          throw new Error(`Chunked upload failed to bind <input type="file"> matching ${rawSel}; refusing to fall back to an unrelated input[type="file"]`);
        }
        return { id, result: { ok: true, fileCount: commitRes.fileCount, via: "chunkedDataTransfer" } };
      }
      throw new Error(`Unknown uploadFileChunk stage: ${stage}`);
    }
    if (method === "reloadExtension") {
      setTimeout(() => {
        if (chrome.runtime && typeof chrome.runtime.reload === "function") {
          chrome.runtime.reload();
        }
      }, 25);
      return { id, result: { reloading: true } };
    }
    if (method === "createBrowserTab") {
      return await handleCreateBrowserTab(id, params, handleRpc);
    }
    if (method === "finishTabRecycle") {
      return await finishTabRecycle(id, params);
    }
    if (method === "navigate" || method === "goto") {
      return await handleNavigate(id, params);
    }
    if (method === "listTabs") {
      return await handleListTabs(id, params);
    }
    if (method === "getTab") {
      return await handleGetTab(id, params);
    }
    if (method === "getTabInfo") {
      return await handleGetTabInfo(id, params);
    }
    if (method === "setInputFiles") {
      const { tabId, selector = "input[type='file']", files = [], inlineFiles = null, inlineSkipped = "" } = params;
      const res = await setInputFilesOnTab(tabId, selector, files, inlineFiles, inlineSkipped);
      return { id, result: res };
    }
    if (method === "evaluate") {
      const { tabId, expression, arg, runtimeInit, awaitPromise = true } = params;
      const curTab = await getLiveTabOrThrow(tabId);
      if (curTab && curTab.audible) {
        void maybeAutoMuteTab(tabId, curTab);
      }
      const curTabUrl = curTab ? String(curTab.url || curTab.pendingUrl || "") : "";
      rememberAgentTabUrl(tabId, curTabUrl);
      await ensureResponsiveTabDebugger(tabId, curTabUrl, 3000);
      const wrappedExpr = runtimeInit
        ? expression
        : `((__fn, __arg) => (typeof __fn === "function" ? __fn(__arg) : __fn))((${expression}), ${JSON.stringify(arg === undefined ? null : arg)})`;
      const trackDownloadAction = !runtimeInit;
      if (trackDownloadAction) {
        beginAgentDownloadAction(tabId, curTabUrl);
        if (attachedDebuggers.has(tabId)) {
          await enableFetchDownloadInterception(tabId);
        }
      }
      try {
        const result = await evalInTab(tabId, wrappedExpr, awaitPromise);
        return { id, result };
      } catch (err) {
        if (!isNavigationError(err)) throw err;
        return { id, error: `Evaluation outcome is indeterminate after navigation. ${err.message || err}` };
      } finally {
        if (trackDownloadAction) endAgentDownloadAction();
      }
    }
    if (method === "autofill") {
      return { id, result: await handleAutofill(params) };
    }
    if (method === "executeBatch") {
      return await handleExecuteBatch(id, params);
    }
    if (method === "capturePreview") {
      const { tabId, maxWidth = 1440 } = params;
      const preview = await captureViewportPreview(tabId, maxWidth, null, 1200);
      return { id, result: preview };
    }
    if (method === "stopScreencast") {
      stopLiveScreencast(params.tabId);
      return { id, result: { stopped: true } };
    }
    if (method === "captureClip") {
      const { tabId, clip } = params;
      const cdpParams = { format: "png" };
      if (clip) cdpParams.clip = { ...clip, scale: clip.scale || 1 };
      const shot = await sendDebuggerCommand(tabId, "Page.captureScreenshot", cdpParams);
      return { id, result: shot };
    }
    if (method === "closeTab") {
      return await handleCloseTab(id, params);
    }
    if (method === "closeAgentTabs") {
      return await handleCloseAgentTabs(id, params);
    }
    if (method === "retireOwner") {
      return await handleRetireOwner(id, params);
    }
    if (method === "sweepTabs") {
      const res = await sweepAgentTabs(params || {});
      return { id, result: res };
    }
    if (method === "reapAgentTabs") {
      return { id, result: await reapAgentTabs(params || {}) };
    }
    if (method === "restoreTabClaims") {
      return { id, result: await restoreTabClaims(params || {}) };
    }
    if (method === "setCleanupPolicy") {
      return await handleSetCleanupPolicy(id, params);
    }
    if (method === "setTabKeep") {
      return await handleSetTabKeep(id, params, requireCurrent);
    }
    if (method === "setTabMuted") {
      return await handleSetTabMuted(id, params, requireCurrent);
    }
    if (method === "reopenTab") {
      return await handleReopenTab(id, params);
    }
    if (method === "closeTabGroup") {
      return await handleCloseTabGroup(id, params);
    }
    if (method === "listExtensions") {
      if (!chrome.management || typeof chrome.management.getAll !== "function") {
        throw new Error('chrome.management API unavailable; reload the MV3 extension to grant the "management" permission');
      }
      const items = (await chrome.management.getAll()) || [];
      const selfId = (chrome.runtime && chrome.runtime.id) ? String(chrome.runtime.id) : "";
      return {
        id,
        result: {
          extensions: items.filter(Boolean).map(formatExtensionInfo),
          selfId
        }
      };
    }
    if (method === "setExtensionEnabled") {
      if (!chrome.management || typeof chrome.management.setEnabled !== "function") {
        throw new Error('chrome.management API unavailable; reload the MV3 extension to grant the "management" permission');
      }
      const targetId = String(params.id || params.extensionId || "").trim();
      if (!targetId) {
        throw new Error("setExtensionEnabled requires extension 'id'");
      }
      if (typeof params.enabled !== "boolean") {
        throw new Error("setExtensionEnabled requires boolean 'enabled'");
      }
      const selfId = (chrome.runtime && chrome.runtime.id) ? String(chrome.runtime.id) : "";
      if (!params.enabled && selfId && targetId === selfId) {
        throw new Error(`Refusing to disable the active Faster Mac Use bridge extension (${selfId})`);
      }
      await chrome.management.setEnabled(targetId, params.enabled);
      let updated = null;
      if (typeof chrome.management.get === "function") {
        try {
          updated = await chrome.management.get(targetId);
        } catch (_) {
          updated = null;
        }
      }
      if (!updated && typeof chrome.management.getAll === "function") {
        try {
          const all = (await chrome.management.getAll()) || [];
          updated = all.find(e => e && e.id === targetId) || null;
        } catch (_) {
          updated = null;
        }
      }
      return {
        id,
        result: updated
          ? formatExtensionInfo(updated)
          : { id: targetId, name: String(params.name || ""), enabled: params.enabled, type: "", version: "" }
      };
    }
    if (method === "bgFetch") {
      const res = await handleBgFetch(params);
      return { id, result: res };
    }
    if (method === "bgFetchBatch") {
      const res = await handleBgFetchBatch(params);
      return { id, result: res };
    }
    if (method === "startNetworkCapture") {
      const tabId = Number(params.tabId);
      if (!Number.isFinite(tabId) || tabId <= 0) {
        throw new Error("startNetworkCapture requires a valid numeric 'tabId'");
      }
      await ensureDebuggerAndFocusEmulation(tabId);
      requireCurrent?.();
      const maxEvents = Math.max(10, Math.min(500, Number(params.maxEvents || 150)));
      const maxBodyChars = Math.max(4096, Math.min(2097152, Number(params.maxBodyChars || 524288)));
      const readGuard = Boolean(params.readGuard);
      capturingNetworkTabs.set(tabId, {
        maxEvents,
        maxBodyChars,
        includeBodies: params.includeBodies !== false,
        readGuard,
        blockedWrites: [],
        startedAt: Date.now(),
        records: []
      });
      await chrome.debugger.sendCommand({ tabId }, "Network.enable", {
        maxPostDataSize: 262144,
        maxResourceBufferSize: 2097152,
        maxTotalBufferSize: 16777216
      });
      if (readGuard) {
        await chrome.debugger.sendCommand({ tabId }, "Fetch.enable", {
          patterns: [
            { requestStage: "Request", resourceType: "XHR" },
            { requestStage: "Request", resourceType: "Fetch" }
          ]
        });
      }
      return { id, result: { ok: true, tabId, capturing: true, readGuard } };
    }
    if (method === "stopNetworkCapture") {
      const tabId = Number(params.tabId);
      const cap = capturingNetworkTabs.get(tabId);
      capturingNetworkTabs.delete(tabId);
      for (const k of Array.from(capturePendingRequests.keys())) {
        if (k.startsWith(`${tabId}:`)) capturePendingRequests.delete(k);
      }
      if (attachedDebuggers.has(tabId)) {
        try {
          await chrome.debugger.sendCommand({ tabId }, "Network.enable", {
            maxPostDataSize: 0,
            maxResourceBufferSize: 0,
            maxTotalBufferSize: 0
          });
          if (cap && cap.readGuard) {
            await chrome.debugger.sendCommand({ tabId }, "Fetch.disable", {});
          }
        } catch (err) {
          console.warn("[fmu] Network.enable reset skipped:", err && err.message ? err.message : err);
        }
      }
      return { id, result: { ok: true, tabId, capturing: false, records: cap ? cap.records : [], blockedWrites: cap ? (cap.blockedWrites || []) : [] } };
    }
    if (method === "getCapturedNetwork") {
      const tabId = Number(params.tabId);
      const cap = capturingNetworkTabs.get(tabId);
      const records = cap ? cap.records.slice() : [];
      if (cap && params.clear) {
        cap.records = [];
      }
      return { id, result: { ok: true, tabId, capturing: Boolean(cap), records } };
    }
    if (method === "cdpSubscribe") {
      const tabId = Number(params.tabId);
      if (!Number.isFinite(tabId) || tabId <= 0) {
        throw new Error("cdpSubscribe requires a valid numeric 'tabId'");
      }
      await ensureDebuggerAndFocusEmulation(tabId);
      cdpEventTabs.add(tabId);
      return { id, result: { ok: true, tabId, subscribed: true } };
    }
    if (method === "cdpUnsubscribe") {
      const tabId = Number(params.tabId);
      cdpEventTabs.delete(tabId);
      return { id, result: { ok: true, tabId, subscribed: false } };
    }
    if (method === "humanizedClick") {
      const tabId = Number(params.tabId);
      if (!Number.isFinite(tabId) || tabId <= 0) {
        throw new Error("humanizedClick requires a valid numeric 'tabId'");
      }
      debuggerLastUsedAt.set(tabId, Date.now());
      await dispatchHumanizedClick(tabId, Number(params.x), Number(params.y), { warmth: params.warmth !== false });
      return { id, result: { ok: true } };
    }
    if (method === "recaptchaFrame") {
      const tabId = Number(params.tabId);
      if (!Number.isFinite(tabId) || tabId <= 0) {
        throw new Error("recaptchaFrame requires a valid numeric 'tabId'");
      }
      return { id, result: await readRecaptchaChallengeFrame(tabId) };
    }
    if (method === "cdp") {
      const { tabId } = params;
      const cdpMethod = params.cdpMethod || params.method;
      const cdpParams = params.cdpParams || params.commandParams || {};
      debuggerLastUsedAt.set(tabId, Date.now());
      const res = await sendDebuggerCommand(tabId, cdpMethod, cdpParams);
      return { id, result: res };
    }
    throw new Error(`Unknown extension RPC method: ${method}`);
  } catch (err) {
    return { id, error: String(err.message || err) };
  } finally {
    if (requireCurrent) recycleChecks.delete(rawRpcTid);
    if (rpcTabId !== null) {
      const nextCount = Math.max(0, (inFlightRpcCounts.get(rpcTabId) || 1) - 1);
      if (nextCount === 0) inFlightRpcCounts.delete(rpcTabId);
      else inFlightRpcCounts.set(rpcTabId, nextCount);
      touchAgentTab(rpcTabId);
    }
  }
}

// Compute once per service worker from the installed sources, even for unpacked builds.
async function extensionBuild() {
  const files = ["manifest.json", "background.js", ...[
    "autofill", "cdp_input", "debugger", "downloads", "eval_upload", "execute_batch",
    "network", "rpc_tabs", "screencast", "state", "tab_claims"
  ].map(name => `lib/${name}.js`)];
  const sources = await Promise.all(files.map(async file => {
    const response = await fetch(chrome.runtime.getURL(file));
    return response.text();
  }));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(sources.join("\n")));
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
}
const buildFingerprint = extensionBuild().catch(() => "");

function connectRelay() {
  if (extState.isConnecting || (extState.ws && (extState.ws.readyState === WebSocket.OPEN || extState.ws.readyState === WebSocket.CONNECTING))) {
    return;
  }
  extState.isConnecting = true;
  try {
    extState.ws = new WebSocket(extState.relayUrl);
    extState.ws.onopen = async () => {
      extState.isConnecting = false;
      try {
        const extVer = (chrome.runtime && typeof chrome.runtime.getManifest === "function" && chrome.runtime.getManifest() && chrome.runtime.getManifest().version) || "1.1.0";
        let allowFileSchemeAccess = null;
        if (chrome.extension && typeof chrome.extension.isAllowedFileSchemeAccess === "function") {
          try { allowFileSchemeAccess = Boolean(await chrome.extension.isAllowedFileSchemeAccess()); } catch (_) { allowFileSchemeAccess = null; }
        }
        let profileId = "";
        if (chrome.storage && chrome.storage.local && typeof chrome.storage.local.get === "function") {
          try {
            const stored = await chrome.storage.local.get(["fmuProfileId"]);
            profileId = stored && typeof stored.fmuProfileId === "string" ? stored.fmuProfileId.trim() : "";
            if (!profileId) {
              profileId = (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function")
                ? crypto.randomUUID()
                : `prof-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
              if (typeof chrome.storage.local.set === "function") {
                await chrome.storage.local.set({ fmuProfileId: profileId });
              }
            }
          } catch (_) {
            profileId = "";
          }
        }
        let windowIds = [];
        if (chrome.windows && typeof chrome.windows.getAll === "function") {
          try {
            const wins = (await chrome.windows.getAll({})) || [];
            windowIds = wins.filter(w => w && typeof w.id === "number").map(w => w.id);
          } catch (_) {
            windowIds = [];
          }
        }
        const extensionBuild = await buildFingerprint;
        if (extState.ws && extState.ws.readyState === WebSocket.OPEN) {
          const helloMsg = { type: "hello", client: "fmu-mv3-extension", version: extVer, formTargets: true, extensionBuild, allowFileSchemeAccess, wantsBridgeConfig: true };
          if (profileId) helloMsg.profileId = profileId;
          if (windowIds.length > 0) helloMsg.windowIds = windowIds;
          extState.ws.send(JSON.stringify(helloMsg));
          if (isAgentDownloadWindowActive()) {
            for (const tid of Array.from(attachedDebuggers)) {
              void enableFetchDownloadInterception(tid);
            }
          }
        }
      } catch (err) {
        console.warn("[fmu] bridge hello handshake failed:", err && err.message ? err.message : err);
      }
    };
    extState.ws.onmessage = async (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg && msg.type === "bridgeConfig") {
        if (typeof msg.promptForDownload === "boolean") {
          extState.promptForDownload = msg.promptForDownload;
        }
        return;
      }
      if (msg && msg.type === "saveAgentDownloadAck" && msg.reqId !== undefined) {
        const waiter = pendingBridgeAcks.get(msg.reqId);
        if (waiter) {
          pendingBridgeAcks.delete(msg.reqId);
          waiter(msg);
        }
        return;
      }
      if (!msg || !msg.method) return;
      const resp = await handleRpc(msg);
      if (extState.ws && extState.ws.readyState === WebSocket.OPEN) {
        extState.ws.send(JSON.stringify(resp));
      }
    };
    extState.ws.onclose = () => {
      extState.isConnecting = false;
      extState.ws = null;
      cdpEventTabs.clear();
      clearPendingPreview();
      void stopLiveScreencast();
      void disableAllFetchInterception();
      rejectAllPendingBridgeAcks("closed");
      void reconcileActiveAgentDownloads();
      scheduleReconnect(500);
    };
    extState.ws.onerror = () => {
      extState.isConnecting = false;
      extState.ws = null;
      cdpEventTabs.clear();
      clearPendingPreview();
      void stopLiveScreencast();
      void disableAllFetchInterception();
      rejectAllPendingBridgeAcks("error");
      void reconcileActiveAgentDownloads();
      scheduleReconnect(500);
    };
  } catch (_) {
    extState.isConnecting = false;
    extState.ws = null;
    scheduleReconnect(800);
  }
}

void cleanupDnrSessionRules();
connectRelay();

export { handleRpc, scheduleReconnect, connectRelay };
export * from "./lib/state.js";
export * from "./lib/debugger.js";
export * from "./lib/screencast.js";
export * from "./lib/network.js";
export * from "./lib/cdp_input.js";
export * from "./lib/eval_upload.js";
export * from "./lib/tab_claims.js";
export * from "./lib/downloads.js";
export * from "./lib/execute_batch.js";
export * from "./lib/rpc_tabs.js";
