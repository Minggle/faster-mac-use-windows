// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import {
  sessionGroups,
  sessionTabs,
  recycledAliases,
  attachedDebuggers,
  debuggerLastUsedAt,
  verifiedRendererTabs,
  initializedRuntimeTabs,
  agentTabClaims,
  recentlyActivatedTabIds,
  pendingGroupChecks,
  removedTabIds,
  tabNavGenerations,
  isTabInFlight,
  navigatingTabIds,
  recycleChecks,
  extState,
  bumpTabNavGeneration,
  pushBridgeEvent,
  markFmuGroupingTabs,
  getHostname,
  hasUrlScheme,
  normalizeNavUrl,
  isDebuggableTabUrl,
  withTimeout,
  isDiscardedTab
} from "./state.js";
import { waitForTabLoad, ensureDebuggerAndFocusEmulation, enableFetchDownloadInterception, detachDebugger } from "./debugger.js";
import { stopLiveScreencast, startLiveScreencast, clearPendingPreview, scheduleAsyncPreviewPush } from "./screencast.js";
import {
  loadAgentTabClaims,
  saveAgentTabClaims,
  isAgentGroupTitle,
  isAgentGroupId,
  isKeepHeld,
  hasActiveDownloadForTab,
  claimTab,
  bindSessionTab,
  foreignTabIds,
  releaseTabClaims,
  maybeAutoMuteTab,
  mergeCleanupPolicy,
  getProtectedCloseReason,
  normalizeClaimRecord,
  keepExpiryFor,
  restoreTabClaims,
  findRecyclableBlankTab,
  recyclableBlank,
  findGroupWindowId,
  ensureAgentGroup,
  closeChromeTabIgnoringBeforeUnload
} from "./tab_claims.js";
import { rememberAgentTabUrl, beginAgentDownloadAction, endAgentDownloadAction, looksLikeDirectDownloadUrl } from "./downloads.js";

// An MV3 reply can race the ledger's human-touch event. Never publish a
// provisional session alias. A replaced claim invalidates its receipt too.
const pendingRecycles = new WeakMap();
// A split request may continue after the create/reattach response. Tie its
// remaining RPCs to this exact claim, including across same-owner rebinds.
const continuations = new WeakMap();

export function checkRecycleTarget(tabId, token) {
  const claim = agentTabClaims.get(tabId);
  const target = continuations.get(claim);
  if (!target || target.token !== token || sessionTabs.get(target.sessionId) !== tabId
      || claim.owner !== target.owner || !claim.opened || claim.userTouched
      || pendingGroupChecks.has(tabId) || removedTabIds.has(tabId)) {
    throw new Error("Tab reuse interrupted: target ownership changed");
  }
}

function bindRecycledTab(sessionId, tabId) {
  const previous = sessionTabs.get(sessionId);
  if (previous === tabId) return;
  recycledAliases.get(previous)?.delete(sessionId);
  if (!recycledAliases.has(tabId)) recycledAliases.set(tabId, new Set());
  recycledAliases.get(tabId).add(sessionId);
  sessionTabs.set(sessionId, tabId);
}

export async function finishTabRecycle(id, { tabId, token, accepted }) {
  const claim = agentTabClaims.get(tabId);
  const pending = pendingRecycles.get(claim);
  if (!pending || pending.token !== token) return { id, result: { bound: false } };
  pendingRecycles.delete(claim);
  const { sessionId, previous, attached, ownership } = pending;
  const bound = accepted && ownership.owned() && sessionTabs.get(sessionId) === previous;
  if (bound) {
    bindRecycledTab(sessionId, tabId);
    continuations.set(claim, { sessionId, token, owner: claim.owner });
  } else if (attached && !isTabInFlight(tabId)) await detachDebugger(tabId);
  return { id, result: { bound } };
}

export async function handleCreateBrowserTab(id, params, runSubRpc) {
  clearPendingPreview();
  const {
    url = "about:blank",
    sessionName = "Agent",
    sessionId = "default",
    color = "blue",
    window: windowFilter,
    windowId: explicitWindowId,
    chromeTabId: explicitChromeTabId,
    reuseExisting = false,
    reattach = false,
    navigateIfReused = false,
    timeoutMs = 10000,
    owner = "",
    agent = "",
    ephemeral = undefined,
    keep = undefined,
    keepReason = undefined,
    handoff = false,
    recycle = true,
    allowAudio = undefined,
    audio = undefined,
    mute = undefined,
    cleanupPolicy = null
  } = params;
  if (cleanupPolicy && typeof cleanupPolicy === "object") {
    extState.lastCleanupPolicy = mergeCleanupPolicy(cleanupPolicy);
  }
  const claimMeta = {};
  if (handoff) {
    claimMeta.keep = true;
    claimMeta.keepReason = String(keepReason || "handoff");
  } else if (keep !== undefined) {
    claimMeta.keep = Boolean(keep);
    if (keepReason !== undefined) claimMeta.keepReason = String(keepReason || "");
  }
  if (ephemeral !== undefined) {
    claimMeta.ephemeral = Boolean(ephemeral);
  }
  let explicitAllowAudio = undefined;
  if (allowAudio !== undefined) explicitAllowAudio = Boolean(allowAudio);
  else if (audio !== undefined) explicitAllowAudio = Boolean(audio);
  else if (mute !== undefined) explicitAllowAudio = !Boolean(mute);
  if (explicitAllowAudio !== undefined) {
    claimMeta.allowAudio = explicitAllowAudio;
    if (explicitAllowAudio) claimMeta.autoMuted = false;
  }
  const hasClaimMeta = Object.keys(claimMeta).length > 0;

  const applyCreateAudioPolicy = async (targetTabId, liveTabObj) => {
    if (explicitAllowAudio === true) {
      if (liveTabObj && liveTabObj.mutedInfo && liveTabObj.mutedInfo.muted === true && chrome.tabs && typeof chrome.tabs.update === "function") {
        try { await chrome.tabs.update(targetTabId, { muted: false }); } catch (err) { console.warn("[fmu] unmute tab skipped:", err && err.message ? err.message : err); }
      }
      return;
    }
    if (mute === true) {
      if ((!liveTabObj || !(liveTabObj.mutedInfo && liveTabObj.mutedInfo.muted === true)) && chrome.tabs && typeof chrome.tabs.update === "function") {
        try { await chrome.tabs.update(targetTabId, { muted: true }); } catch (err) { console.warn("[fmu] mute tab skipped:", err && err.message ? err.message : err); }
      }
      return;
    }
    if (liveTabObj && liveTabObj.audible) {
      await maybeAutoMuteTab(targetTabId, liveTabObj);
    }
  };

  const finalizeCreateTabResult = async (baseRes, requireCurrent = null) => {
    if (params.batchReq && baseRes && baseRes.tabId !== undefined) {
      const subResp = await runSubRpc({
        id,
        method: "executeBatch",
        params: {
          tabId: baseRes.tabId,
          runtimeJs: params.runtimeJs,
          runtimeVersion: params.runtimeVersion,
          batchReq: params.batchReq.formTarget
            ? { ...params.batchReq, formTarget: {
                ...params.batchReq.formTarget, tabId: params.batchReq.formTarget.tabId ?? baseRes.tabId
              } }
            : params.batchReq
        }
      }, baseRes.recycled, requireCurrent);
      requireCurrent?.();
      if (subResp && subResp.error) {
        return { id, result: { ...baseRes, batchError: String(subResp.error.message || subResp.error) } };
      }
      if (subResp && subResp.result) {
        return {
          id,
          result: {
            ...baseRes,
            url: subResp.result.url || baseRes.url,
            title: subResp.result.title || baseRes.title,
            batchResult: subResp.result
          }
        };
      }
    }
    if (params.skipPreview !== true && baseRes && baseRes.tabId !== undefined) {
      scheduleAsyncPreviewPush(baseRes.tabId);
    }
    return { id, result: baseRes };
  };

  const previous = sessionTabs.get(sessionId);
  const foreign = await foreignTabIds(owner);
  const hasTarget = url && url !== "about:blank";
  const target = hasTarget && reuseExisting ? new URL(normalizeNavUrl(url)) : null;
  const matchesReuseUrl = tab => {
    if (!target) return true;
    const live = new URL(tab.url || tab.pendingUrl || "about:blank");
    if (live.origin === "null") return live.href === target.href;
    if (live.origin !== target.origin) {
      if (hasUrlScheme(url) || url.includes("/") || live.protocol !== target.protocol
          || live.host !== "www." + target.host) return false;
    }
    return (target.pathname === "/" && !target.search && !target.hash) || live.href.startsWith(target.href);
  };
  if (explicitChromeTabId !== undefined && explicitChromeTabId !== null) {
    const targetCid = Number(explicitChromeTabId);
    let directTab = null;
    if (chrome.tabs && typeof chrome.tabs.get === "function") {
      try { directTab = await chrome.tabs.get(targetCid); } catch (_) { directTab = null; }
    }
    if (!directTab && chrome.tabs && typeof chrome.tabs.query === "function") {
      const queried = (await chrome.tabs.query({})) || [];
      directTab = queried.find(t => t.id === targetCid && !foreign.has(t.id)) || null;
    }
    if (!directTab || directTab.id !== targetCid || (explicitWindowId !== undefined && directTab.windowId !== explicitWindowId)) {
      throw new Error(`No Chrome tab found with tabId=${targetCid}`);
    }
    if (target && new URL(directTab.url || directTab.pendingUrl || "about:blank").origin !== target.origin) {
      throw new Error("Requested Chrome tab has a different origin");
    }
    const prevGroupId = directTab.groupId;
    const groupId = params.assignGroup === false
      ? directTab.groupId
      : await ensureAgentGroup(directTab.id, sessionName, color, directTab.windowId);
    await bindSessionTab(sessionId, directTab.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
    await applyCreateAudioPolicy(directTab.id, directTab);
    if (params.focusEmulation !== false) {
      try { await ensureDebuggerAndFocusEmulation(directTab.id); } catch (err) { console.warn("[fmu] directTab debugger attach skipped:", err && err.message ? err.message : err); }
    }
    return await finalizeCreateTabResult({
      tabId: directTab.id,
      windowId: directTab.windowId,
      groupId,
      sessionName,
      reused: true,
      url: directTab.url || directTab.pendingUrl || "about:blank",
      title: directTab.title || ""
    });
  }

  const allTabs = ((chrome.tabs && typeof chrome.tabs.query === "function")
    ? (await chrome.tabs.query({})) || []
    : []).filter(t => !foreign.has(t.id));
  const wf = String(windowFilter || "").trim().toLowerCase();
  let filterMatchedWindowId = undefined;

  if (reattach && (!url || url === "about:blank")) {
    let reattachedTab = null;
    const savedId = sessionTabs.get(sessionId);
    const recycled = recycledAliases.get(savedId)?.has(sessionId);
    const canResume = () => {
      const claim = agentTabClaims.get(savedId);
      return sessionTabs.get(sessionId) === savedId && recycledAliases.get(savedId)?.has(sessionId)
        && claim?.opened && claim.owner === owner && !claim.userTouched && !pendingGroupChecks.has(savedId);
    };
    if (savedId !== undefined && (!recycled || canResume())) {
      const cand = allTabs.find(t => t.id === savedId) || null;
      if (cand && !isDiscardedTab(cand)) {
        reattachedTab = cand;
      } else if (!cand && chrome.tabs && typeof chrome.tabs.get === "function") {
        try {
          const fetched = await chrome.tabs.get(savedId);
          if (fetched && !isDiscardedTab(fetched)) reattachedTab = fetched;
        } catch (_) {
          reattachedTab = null;
        }
      }
    }
    if (!reattachedTab || String(reattachedTab.url || "") === "about:blank") {
      const { groupId: existingGid } = await findGroupWindowId(sessionName, explicitWindowId);
      if (existingGid !== undefined) {
        const groupTabs = allTabs.filter(t => t.groupId === existingGid && !isDiscardedTab(t)
          && !agentTabClaims.get(t.id)?.userTouched && !pendingGroupChecks.has(t.id)
          && !pendingRecycles.has(agentTabClaims.get(t.id)));
        const nonBlank = groupTabs.filter(t => {
          const u = String(t.url || t.pendingUrl || "");
          return u && u !== "about:blank" && !u.startsWith("chrome://newtab");
        });
        if (nonBlank.length > 0) {
          reattachedTab = nonBlank[nonBlank.length - 1];
        } else if (!reattachedTab && groupTabs.length > 0) {
          reattachedTab = groupTabs[groupTabs.length - 1];
        }
      }
    }
    if (reattachedTab && reattachedTab.id !== undefined) {
      const prevGroupId = reattachedTab.groupId;
      let recycleGuard;
      const requireCurrent = recycled && reattachedTab.id === savedId ? () => {
        if (recycleGuard) checkRecycleTarget(savedId, recycleGuard);
        else if (!canResume()) throw new Error("Tab reuse interrupted during reattachment");
      } : null;
      const groupId = await ensureAgentGroup(reattachedTab.id, sessionName, color, reattachedTab.windowId, requireCurrent);
      if (requireCurrent) {
        const claim = await claimTab(savedId, owner, false, agent, hasClaimMeta ? claimMeta : null, requireCurrent);
        requireCurrent();
        recycleGuard = crypto.randomUUID();
        continuations.set(claim, { sessionId, token: recycleGuard, owner });
        checkRecycleTarget(savedId, recycleGuard);
      } else {
        await bindSessionTab(sessionId, reattachedTab.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
      }
      await applyCreateAudioPolicy(reattachedTab.id, reattachedTab);
      if (params.focusEmulation !== false) {
        try { await ensureDebuggerAndFocusEmulation(reattachedTab.id); } catch (err) { console.warn("[fmu] reattachedTab debugger attach skipped:", err && err.message ? err.message : err); }
      }
      requireCurrent?.();
      return await finalizeCreateTabResult({
        tabId: reattachedTab.id,
        windowId: reattachedTab.windowId,
        groupId,
        sessionName,
        reused: true,
        reattached: true,
        ...(recycleGuard ? { recycleGuard } : {}),
        url: reattachedTab.url || reattachedTab.pendingUrl || "about:blank",
        title: reattachedTab.title || ""
      }, requireCurrent);
    }
  }

  if (wf) {
    const wfTabs = allTabs.filter(t => {
      if (explicitWindowId !== undefined && t.windowId !== explicitWindowId) return false;
      const tUrl = String(t.url || t.pendingUrl || "").toLowerCase();
      const tTitle = String(t.title || "").toLowerCase();
      return tTitle.includes(wf) || tUrl.includes(wf);
    });
    if (wfTabs.length > 0) {
      filterMatchedWindowId = wfTabs[0].windowId;
      if (reuseExisting) {
        const match = wfTabs.find(t => !isDiscardedTab(t) && matchesReuseUrl(t));
        if (match && match.id !== undefined) {
          const prevGroupId = match.groupId;
          const groupId = await ensureAgentGroup(match.id, sessionName, color, match.windowId);
          await bindSessionTab(sessionId, match.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
          const curMatchUrl = String(match.url || match.pendingUrl || "");
          let finalReusedUrl = curMatchUrl || url;
          let finalReusedTitle = match.title || "";
          let latestMatchTab = match;
          if (navigateIfReused) {
            const targetNavUrl = normalizeNavUrl(url);
            initializedRuntimeTabs.delete(match.id);
            await chrome.tabs.update(match.id, { url: targetNavUrl, active: false });
            await waitForTabLoad(match.id, timeoutMs, targetNavUrl, curMatchUrl);
            finalReusedUrl = targetNavUrl;
            if (chrome.tabs && typeof chrome.tabs.get === "function") {
              try {
                const rt = await chrome.tabs.get(match.id);
                if (rt) {
                  latestMatchTab = rt;
                  finalReusedUrl = rt.url || rt.pendingUrl || finalReusedUrl;
                  finalReusedTitle = rt.title || finalReusedTitle;
                }
              } catch (err) {
                console.warn("[fmu] reused tab refresh skipped:", err && err.message ? err.message : err);
              }
            }
          }
          await applyCreateAudioPolicy(match.id, latestMatchTab);
          if (params.focusEmulation !== false) {
            try { await ensureDebuggerAndFocusEmulation(match.id); } catch (err) { console.warn("[fmu] reused tab debugger attach skipped:", err && err.message ? err.message : err); }
          }
          return await finalizeCreateTabResult({
            tabId: match.id,
            windowId: match.windowId,
            groupId,
            sessionName,
            reused: true,
            url: finalReusedUrl,
            title: finalReusedTitle
          });
        }
      }
    }
  } else if (reuseExisting && url && url !== "about:blank") {
    const match = allTabs.find(t => {
      if (isDiscardedTab(t)) return false;
      if (explicitWindowId !== undefined && t.windowId !== explicitWindowId) return false;
      return matchesReuseUrl(t);
    });
    if (match && match.id !== undefined) {
      const prevGroupId = match.groupId;
      const groupId = await ensureAgentGroup(match.id, sessionName, color, match.windowId);
      await bindSessionTab(sessionId, match.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
      await applyCreateAudioPolicy(match.id, match);
      if (params.focusEmulation !== false) {
        try { await ensureDebuggerAndFocusEmulation(match.id); } catch (err) { console.warn("[fmu] matched tab debugger attach skipped:", err && err.message ? err.message : err); }
      }
      return await finalizeCreateTabResult({
        tabId: match.id,
        windowId: match.windowId,
        groupId,
        sessionName,
        reused: true,
        url: match.url || match.pendingUrl || normalizeNavUrl(url),
        title: match.title || ""
      });
    }
  } else if (reuseExisting && (!url || url === "about:blank")) {
    const { groupId: existingGid } = await findGroupWindowId(sessionName, explicitWindowId);
    if (existingGid !== undefined) {
      const groupTabs = allTabs.filter(t => t.groupId === existingGid && !isDiscardedTab(t));
      const nonBlank = groupTabs.filter(t => {
        const u = String(t.url || t.pendingUrl || "");
        return u && u !== "about:blank" && !u.startsWith("chrome://newtab");
      });
      const match = nonBlank.length > 0
        ? nonBlank[nonBlank.length - 1]
        : (groupTabs.length > 0 ? groupTabs[groupTabs.length - 1] : null);
      if (match && match.id !== undefined) {
        const prevGroupId = match.groupId;
        const groupId = await ensureAgentGroup(match.id, sessionName, color, match.windowId);
        await bindSessionTab(sessionId, match.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
        await applyCreateAudioPolicy(match.id, match);
        if (params.focusEmulation !== false) {
          try { await ensureDebuggerAndFocusEmulation(match.id); } catch (err) { console.warn("[fmu] matched tab debugger attach skipped:", err && err.message ? err.message : err); }
        }
        return await finalizeCreateTabResult({
          tabId: match.id,
          windowId: match.windowId,
          groupId,
          sessionName,
          reused: true,
          url: match.url || match.pendingUrl || "about:blank",
          title: match.title || ""
        });
      }
    }
  }

  let targetWindowId = explicitWindowId !== undefined ? explicitWindowId : filterMatchedWindowId;
  if (targetWindowId === undefined) {
    const { windowId: groupWinId } = await findGroupWindowId(sessionName);
    if (groupWinId !== undefined) {
      targetWindowId = groupWinId;
    }
  }
  if (targetWindowId === undefined && url && url !== "about:blank") {
    const wantHost = getHostname(url);
    if (wantHost) {
      const sameHostTab = allTabs.find(t => getHostname(t.url || t.pendingUrl) === wantHost);
      if (sameHostTab && sameHostTab.windowId !== undefined) {
        targetWindowId = sameHostTab.windowId;
      }
    }
  }
  if (targetWindowId === undefined && chrome.windows && typeof chrome.windows.getAll === "function") {
    try {
      const wins = await chrome.windows.getAll({ windowTypes: ["normal"] });
      if (Array.isArray(wins) && wins.length > 0) {
        const bgWin = wins.find(w => !w.focused) || wins[0];
        if (bgWin && bgWin.id !== undefined) {
          targetWindowId = bgWin.id;
        }
      }
    } catch (err) {
      console.warn("[fmu] background window lookup skipped:", err && err.message ? err.message : err);
    }
  }

  const navUrl = (url && url !== "about:blank" && !/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(String(url)))
    ? `https://${url}`
    : url;
  const createOpts = { url: navUrl, active: false };
  if (targetWindowId !== undefined) {
    createOpts.windowId = targetWindowId;
  }
  const trackDownloadAction = Boolean(navUrl && navUrl !== "about:blank");
  if (trackDownloadAction) beginAgentDownloadAction(null, navUrl);
  let reuse = null;
  let recycled = false;
  try {
    let tab = null;
    if (recycle !== false && navUrl && navUrl !== "about:blank") {
      const candidate = await findRecyclableBlankTab(owner, sessionName, targetWindowId);
      if (candidate) {
        const { id: tid, windowId, groupId } = candidate.tab;
        reuse = watchClaim(tid, candidate.claim);
        if (reuse.current() && !isTabInFlight(tid) && params.focusEmulation !== false && chrome.debugger?.sendCommand) {
          try {
            await withTimeout(ensureDebuggerAndFocusEmulation(tid, reuse), 1500, "debugger attach timed out");
            if (reuse.current()) await enableFetchDownloadInterception(tid);
          } catch (err) {
            console.warn("[fmu] recycled tab pre-nav debugger attach skipped:", err && err.message ? err.message : err);
          }
        }
        // The query only selected a candidate. Verify the live slot immediately
        // before dispatch. Once submitted, even an error cannot justify a replay.
        const live = await chrome.tabs.get(tid).catch(() => null);
        if (recyclableBlank(live) && live.id === tid && live.windowId === windowId && live.groupId === groupId
            && reuse.current() && !isTabInFlight(tid)) {
          recycled = true;
          navigatingTabIds.add(tid);
          initializedRuntimeTabs.delete(tid);
          bumpTabNavGeneration(tid);
          rememberAgentTabUrl(tid, navUrl);
          tab = await chrome.tabs.update(tid, { url: navUrl, active: false }) || live;
          if (tab.windowId !== windowId || tab.groupId !== groupId || tab.active || tab.pinned) {
            throw new Error("tab changed during navigation");
          }
        } else {
          reuse.abandoned = true;
          if (reuse.attached && !isTabInFlight(tid)) await detachDebugger(tid);
          reuse = null;
        }
      }
    }
    if (!tab) {
      const preAttachForDownload = Boolean(
        navUrl
        && navUrl !== "about:blank"
        && looksLikeDirectDownloadUrl(navUrl)
        && params.focusEmulation !== false
        && chrome.tabs
        && typeof chrome.tabs.update === "function"
        && chrome.debugger
        && typeof chrome.debugger.sendCommand === "function"
      );
      const initialCreateOpts = preAttachForDownload
        ? { ...createOpts, url: "about:blank" }
        : createOpts;
      try {
        tab = await chrome.tabs.create(initialCreateOpts);
      } catch (err) {
        if (String(err && err.message || err).includes("No current window") && chrome.windows && typeof chrome.windows.create === "function") {
          const win = await chrome.windows.create({ url: initialCreateOpts.url, focused: false });
          tab = (win && Array.isArray(win.tabs) && win.tabs[0])
            ? win.tabs[0]
            : await chrome.tabs.create({ url: initialCreateOpts.url, active: false, windowId: win.id });
        } else {
          throw err;
        }
      }
      if (preAttachForDownload && tab && tab.id !== undefined) {
        rememberAgentTabUrl(tab.id, navUrl);
        try {
          await withTimeout(ensureDebuggerAndFocusEmulation(tab.id), 1500, "debugger attach timed out");
          await enableFetchDownloadInterception(tab.id);
        } catch (err) {
          console.warn("[fmu] download pre-nav debugger attach skipped:", err && err.message ? err.message : err);
        }
        await chrome.tabs.update(tab.id, { url: navUrl, active: false });
      }
    }
    rememberAgentTabUrl(tab.id, tab.pendingUrl || tab.url || navUrl);
    const effectiveCreateMeta = recycled && explicitAllowAudio === undefined
      ? { ...claimMeta, allowAudio: false, autoMuted: false }
      : (hasClaimMeta ? claimMeta : null);
    let ownership = reuse;
    const requireCurrent = recycled ? () => {
      if (!ownership.owned() || (ownership === reuse && isKeepHeld(ownership.claim))
          || sessionTabs.get(sessionId) !== previous) {
        throw new Error("tab ownership changed");
      }
    } : null;
    requireCurrent?.();
    if (!recycled) await claimTab(tab.id, owner, true, agent, effectiveCreateMeta);
    const effectiveWinId = tab.windowId !== undefined ? tab.windowId : targetWindowId;
    const groupId = await ensureAgentGroup(tab.id, sessionName, color, effectiveWinId, requireCurrent);
    requireCurrent?.();
    if (!recycled) await bindSessionTab(sessionId, tab.id, owner, undefined, agent, effectiveCreateMeta);
    if (params.focusEmulation !== false && params.skipPreview !== true) {
      startLiveScreencast(tab.id);
    }
    if (navUrl && navUrl !== "about:blank") {
      await waitForTabLoad(tab.id, timeoutMs, navUrl);
      requireCurrent?.();
    }
    if (params.focusEmulation !== false) {
      try { await withTimeout(ensureDebuggerAndFocusEmulation(tab.id, reuse), 2500, "debugger attach timed out"); } catch (err) { console.warn("[fmu] created tab debugger attach skipped:", err && err.message ? err.message : err); }
    }
    let finalUrl = tab.pendingUrl || tab.url || url;
    let finalTitle = tab.title || "";
    let latestTab = tab;
    if (chrome.tabs && typeof chrome.tabs.get === "function") {
      try {
        const refreshedTab = await chrome.tabs.get(tab.id);
        if (refreshedTab) {
          latestTab = refreshedTab;
          finalUrl = refreshedTab.url || refreshedTab.pendingUrl || finalUrl;
          finalTitle = refreshedTab.title || finalTitle;
        }
      } catch (err) {
        if (recycled) throw err;
        console.warn("[fmu] created tab refresh skipped:", err && err.message ? err.message : err);
      }
    }
    // Publish the new binding only after the last asynchronous setup step.
    // A recycled slot still belongs to its previous claim until this handoff.
    if (recycled) {
      if (latestTab.active || latestTab.pinned || latestTab.windowId !== effectiveWinId || latestTab.groupId !== groupId) {
        throw new Error("tab changed during setup");
      }
      const claim = await claimTab(tab.id, owner, true, agent, effectiveCreateMeta, requireCurrent);
      ownership = watchClaim(tab.id, claim);
      requireCurrent();
    }
    await applyCreateAudioPolicy(tab.id, latestTab);
    requireCurrent?.();
    rememberAgentTabUrl(tab.id, finalUrl);
    stopLiveScreencast(tab.id);
    const response = await finalizeCreateTabResult({
      tabId: tab.id,
      windowId: effectiveWinId,
      groupId,
      sessionName,
      ...(recycled ? { recycled: true } : {}),
      url: finalUrl,
      title: finalTitle
    }, requireCurrent);
    if (recycled) {
      requireCurrent();
      if (params.deferRecycleBinding) {
        const token = crypto.randomUUID();
        pendingRecycles.set(ownership.claim, { token, sessionId, previous, attached: reuse.attached, ownership });
        response.result.recycleToken = token;
        response.result.recycleGuard = token;
      } else {
        bindRecycledTab(sessionId, tab.id);
      }
    }
    return response;
  } catch (err) {
    if (!recycled) throw err;
    reuse.abandoned = true;
    stopLiveScreencast(reuse.tid);
    if (reuse.attached) await detachDebugger(reuse.tid);
    throw new Error("Tab reuse interrupted after navigation dispatch: " + (err.message || err));
  } finally {
    if (recycled) navigatingTabIds.delete(reuse.tid);
    if (trackDownloadAction) endAgentDownloadAction();
  }
}

export async function handleNavigate(id, params) {
  clearPendingPreview();
  const { tabId, url, timeoutMs = 10000, skipPreview = false } = params;
  const navUrl = normalizeNavUrl(url);
  initializedRuntimeTabs.delete(tabId);
  bumpTabNavGeneration(tabId);
  const trackDownloadAction = Boolean(navUrl && navUrl !== "about:blank");
  if (trackDownloadAction) beginAgentDownloadAction(tabId, navUrl);
  navigatingTabIds.add(tabId);
  try {
    let prevUrl = "";
    let prevTab = null;
    if (chrome.tabs && typeof chrome.tabs.get === "function") {
      try {
        prevTab = await chrome.tabs.get(tabId);
        if (prevTab) prevUrl = String(prevTab.url || "");
      } catch (_) {
        prevTab = null;
      }
    }
    if (
      prevTab
      && !isDiscardedTab(prevTab)
      && (isDebuggableTabUrl(prevUrl) || !prevUrl || prevUrl === "about:blank")
      && chrome.debugger
      && typeof chrome.debugger.sendCommand === "function"
    ) {
      try {
        await withTimeout(ensureDebuggerAndFocusEmulation(tabId), 1500, "debugger attach timed out");
        await enableFetchDownloadInterception(tabId);
        if (isDebuggableTabUrl(prevUrl)) {
          try {
            await withTimeout(
              chrome.debugger.sendCommand({ tabId }, "Page.handleJavaScriptDialog", { accept: true }),
              300,
              "dialog dismiss timed out"
            );
          } catch (err) {
            console.warn("[fmu] pre-nav dialog dismiss skipped:", err && err.message ? err.message : err);
          }
        }
      } catch (err) {
        console.warn("[fmu] pre-nav debugger setup skipped:", err && err.message ? err.message : err);
      }
    }
    if (!skipPreview) {
      startLiveScreencast(tabId);
    }
    recycleChecks.get(tabId)?.();
    await chrome.tabs.update(tabId, { url: navUrl, active: false });
    if (navUrl && navUrl !== "about:blank") {
      await waitForTabLoad(tabId, timeoutMs, navUrl, prevUrl);
    }
    await ensureDebuggerAndFocusEmulation(tabId);
    let finalUrl = navUrl;
    let tabTitle = "";
    if (chrome.tabs && typeof chrome.tabs.get === "function") {
      try {
        const t = await chrome.tabs.get(tabId);
        if (t) {
          if (t.url || t.pendingUrl) finalUrl = t.url || t.pendingUrl;
          if (t.title) tabTitle = t.title;
          if (t.audible) await maybeAutoMuteTab(tabId, t);
        }
      } catch (err) {
        console.warn("[fmu] post-nav tab info refresh skipped:", err && err.message ? err.message : err);
      }
    }
    rememberAgentTabUrl(tabId, finalUrl);
    stopLiveScreencast(tabId);
    if (!skipPreview) {
      scheduleAsyncPreviewPush(tabId);
    }
    return { id, result: { tabId, url: finalUrl, title: tabTitle } };
  } finally {
    navigatingTabIds.delete(tabId);
    if (trackDownloadAction) endAgentDownloadAction();
  }
}

export async function handleListTabs(id, params) {
  const {
    query: rawQuery = "",
    urlPattern = "",
    window: windowFilter = "",
    windowId: explicitWindowId,
    sessionName = "",
    includeInternal = false
  } = params;
  const allTabs = (chrome.tabs && typeof chrome.tabs.query === "function")
    ? (await chrome.tabs.query({})) || []
    : [];
  const groupTitleById = new Map();
  if (chrome.tabGroups && typeof chrome.tabGroups.query === "function") {
    try {
      const groups = (await chrome.tabGroups.query({})) || [];
      for (const g of groups) {
        if (g && g.id !== undefined) groupTitleById.set(g.id, String(g.title || ""));
      }
    } catch (err) {
      console.warn("[fmu] listTabs tabGroups.query skipped:", err && err.message ? err.message : err);
    }
  }
  const q = String(rawQuery || urlPattern || windowFilter || "").trim().toLowerCase();
  const sn = String(sessionName || "").trim();
  const outTabs = [];
  for (const t of allTabs) {
    if (!t || t.id === undefined) continue;
    if (explicitWindowId !== undefined && t.windowId !== explicitWindowId) continue;
    const u = String(t.url || t.pendingUrl || "");
    const title = String(t.title || "");
    if (!includeInternal && (u.startsWith("chrome://") || u.startsWith("devtools://") || u.startsWith("chrome-extension://"))) {
      continue;
    }
    const gTitle = (t.groupId !== undefined && t.groupId >= 0) ? (groupTitleById.get(t.groupId) || "") : "";
    if (sn && gTitle !== sn) continue;
    if (q && !u.toLowerCase().includes(q) && !title.toLowerCase().includes(q) && !gTitle.toLowerCase().includes(q) && String(t.id) !== q) {
      continue;
    }
    outTabs.push({
      tabId: t.id,
      windowId: t.windowId,
      groupId: t.groupId !== undefined ? t.groupId : -1,
      groupTitle: gTitle,
      active: Boolean(t.active),
      audible: Boolean(t.audible),
      muted: Boolean(t.mutedInfo && t.mutedInfo.muted),
      discarded: isDiscardedTab(t),
      status: String(t.status || ""),
      url: u,
      title
    });
  }
  return { id, result: { tabs: outTabs } };
}

export async function handleGetTab(id, params) {
  const {
    sessionId = "default",
    urlPattern,
    query: queryFilter,
    window: windowFilter,
    windowId: explicitWindowId,
    sessionName,
    tabId,
    chromeTabId,
    allowMissing = false,
    owner = "",
    agent = ""
  } = params;
  const foreign = await foreignTabIds(owner);
  const allTabs = ((chrome.tabs && typeof chrome.tabs.query === "function")
    ? (await chrome.tabs.query({})) || []
    : []).filter(t => !foreign.has(t.id));
  const explicitId = chromeTabId !== undefined ? Number(chromeTabId) : (tabId !== undefined ? Number(tabId) : undefined);
  let match = null;
  if (explicitId !== undefined) {
    match = allTabs.find(t => t.id === explicitId) || null;
    if (!match && chrome.tabs && typeof chrome.tabs.get === "function") {
      try { match = await chrome.tabs.get(explicitId); } catch (_) { match = null; }
    }
    if (!match || match.id !== explicitId || (explicitWindowId !== undefined && match.windowId !== explicitWindowId)) {
      if (allowMissing) return { id, result: { found: false } };
      throw new Error(`No Chrome tab found with tabId=${explicitId}`);
    }
  }
  const pat = String(urlPattern || queryFilter || windowFilter || "").trim().toLowerCase();
  const target = /^https?:\/\//i.test(urlPattern) ? new URL(urlPattern) : null;
  const matchesPattern = t => {
    const url = String(t.url || t.pendingUrl || "");
    if (!target) return url.toLowerCase().includes(pat) || String(t.title || "").toLowerCase().includes(pat);
    const live = new URL(url || "about:blank");
    return live.origin === target.origin && (
      (target.pathname === "/" && !target.search && !target.hash)
      || live.href.replace(/\/+$/, "") === target.href.replace(/\/+$/, "")
    );
  };
  if (!match && !pat && explicitWindowId === undefined && !sessionName && sessionTabs.has(sessionId)) {
    const savedId = sessionTabs.get(sessionId);
    const cand = allTabs.find(t => t.id === savedId) || null;
    if (cand && String(cand.url || cand.pendingUrl || "") !== "about:blank") {
      match = cand;
    }
  }
  if (!match && sessionName) {
    const { groupId: gid } = await findGroupWindowId(sessionName, explicitWindowId);
    if (gid !== undefined) {
      const gTabs = allTabs.filter(t => t.groupId === gid && (explicitWindowId === undefined || t.windowId === explicitWindowId));
      const filtered = pat
        ? gTabs.filter(matchesPattern)
        : gTabs.filter(t => {
            const u = String(t.url || t.pendingUrl || "");
            return u && u !== "about:blank" && !u.startsWith("chrome://newtab");
          });
      if (filtered.length > 0) {
        const liveFiltered = filtered.filter(t => !isDiscardedTab(t));
        const pool = liveFiltered.length > 0 ? liveFiltered : filtered;
        match = pool[pool.length - 1];
      }
    }
  }
  if (!match) {
    const candidates = allTabs.filter(t => {
      if (!t || t.id === undefined) return false;
      if (explicitWindowId !== undefined && t.windowId !== explicitWindowId) return false;
      const u = String(t.url || t.pendingUrl || "");
      if (u.startsWith("chrome://") || u.startsWith("devtools://") || u.startsWith("chrome-extension://") || u.startsWith("chrome-error://")) {
        return false;
      }
      if (!pat) return u !== "" && u !== "about:blank";
      return matchesPattern(t);
    });
    if (candidates.length > 0) {
      const liveCandidates = candidates.filter(t => !isDiscardedTab(t));
      const pool = liveCandidates.length > 0 ? liveCandidates : candidates;
      match = pool.find(t => t.active) || pool[pool.length - 1];
    }
  }
  if (!match) {
    if (allowMissing) return { id, result: { found: false } };
    throw new Error(`No matching Chrome tab found for '${urlPattern || queryFilter || windowFilter || sessionName || sessionId}'`);
  }
  await bindSessionTab(sessionId, match.id, owner, match.groupId, agent);
  if (match.audible) {
    await maybeAutoMuteTab(match.id, match);
  }
  rememberAgentTabUrl(match.id, match.url || match.pendingUrl || "");
  if (params.assignGroup === true && sessionName) {
    try { await ensureAgentGroup(match.id, sessionName, params.color || "blue", match.windowId); } catch (err) { console.warn("[fmu] getTab ensureAgentGroup skipped:", err && err.message ? err.message : err); }
  }
  const isDiscardedMatch = isDiscardedTab(match);
  if (params.focusEmulation !== false && !isDiscardedMatch) {
    try {
      await withTimeout(
        ensureDebuggerAndFocusEmulation(match.id),
        3000,
        `Tab ${match.id} debugger attach timed out`
      );
    } catch (err) {
      console.warn("[fmu] getTab debugger attach skipped:", err && err.message ? err.message : err);
    }
  }
  return {
    id,
    result: {
      found: true,
      reused: true,
      tabId: match.id,
      windowId: match.windowId,
      groupId: match.groupId,
      discarded: isDiscardedMatch,
      url: match.url || match.pendingUrl || "",
      title: match.title || ""
    }
  };
}

export async function handleGetTabInfo(id, params) {
  const tid = Number(params && (params.tabId !== undefined ? params.tabId : params.chromeTabId));
  if (!tid || Number.isNaN(tid)) {
    throw new Error("getTabInfo requires numeric tabId");
  }
  if (!chrome.tabs || typeof chrome.tabs.get !== "function") {
    return { id, result: { found: false } };
  }
  try {
    const t = await chrome.tabs.get(tid);
    if (!t) return { id, result: { found: false } };
    const committedUrl = String(t.url || "");
    const liveUrl = (committedUrl && committedUrl !== "about:blank")
      ? committedUrl
      : String(t.pendingUrl || committedUrl || "");
    return {
      id,
      result: {
        found: true,
        tabId: t.id,
        windowId: t.windowId,
        groupId: t.groupId,
        status: String(t.status || ""),
        audible: Boolean(t.audible),
        muted: Boolean(t.mutedInfo && t.mutedInfo.muted),
        discarded: isDiscardedTab(t),
        url: liveUrl,
        pendingUrl: String(t.pendingUrl || ""),
        title: String(t.title || "")
      }
    };
  } catch (_) {
    return { id, result: { found: false } };
  }
}

// Capture the object as well as mutable activity. Rebinding can replace a
// claim with the same owner and timestamp while Chrome is answering a lookup.
function watchClaim(tid, claim) {
  const { owner, opened, lastUsedAt } = claim;
  const generation = tabNavGenerations.get(tid);
  const owned = () => agentTabClaims.get(tid) === claim && claim.owner === owner
    && claim.opened === opened && claim.lastUsedAt === lastUsedAt && !claim.userTouched
    && !removedTabIds.has(tid) && !(opened && recentlyActivatedTabIds.get(tid)?.created)
    && !pendingGroupChecks.has(tid);
  const current = () => owned() && tabNavGenerations.get(tid) === generation
    && !isKeepHeld(claim) && !hasActiveDownloadForTab(tid);
  return { tid, claim, owned, current };
}

// A sibling close or a group lookup may have outlived the original membership.
async function ungroupAttached(candidates) {
  if (!candidates.length || typeof chrome.tabs.ungroup !== "function") return [];
  const attached = await Promise.all(candidates.map(async ({ item, groupId, windowId }) => {
    if (!item.current()) return;
    const live = await chrome.tabs.get(item.tid).catch(() => null);
    if (live && live.groupId === groupId && live.windowId === windowId) return item;
  }));
  const ready = attached.filter(item => item?.current() && !isTabInFlight(item.tid));
  if (!ready.length) return [];
  const ids = ready.map(item => item.tid);
  try {
    markFmuGroupingTabs(ids);
    await chrome.tabs.ungroup(ids);
    return ready;
  } catch (err) {
    console.warn("[fmu] ungroup skipped:", err && err.message ? err.message : err);
    return [];
  }
}

export async function handleCloseTab(id, params) {
  clearPendingPreview();
  const { tabId, sessionId, force = false } = params;
  const targetId = tabId || (sessionId ? sessionTabs.get(sessionId) : undefined);
  if (!targetId) {
    if (sessionId) sessionTabs.delete(sessionId);
    return { id, result: { closed: false } };
  }
  await loadAgentTabClaims();
  if (Array.isArray(params.ledgerClaims) && params.ledgerClaims.length > 0) {
    await restoreTabClaims({ claims: params.ledgerClaims.filter(c => c && Number(c.tabId) === Number(targetId)) });
  }
  const claim = agentTabClaims.get(targetId);
  const item = claim && watchClaim(targetId, claim);
  let tabObj = null;
  if (chrome.tabs && typeof chrome.tabs.get === "function") {
    try { tabObj = await chrome.tabs.get(targetId); } catch (_) { tabObj = null; }
  }
  // Only an FMU `opened` claim (live or restored from the durable ledger) proves ownership; group titles never do.
  let canClose = Boolean(force) || Boolean(claim && claim.opened);
  let protectedReason = "";
  if (canClose && !force) {
    protectedReason = await getProtectedCloseReason(targetId, tabObj, claim);
    if (!protectedReason && !item.current()) protectedReason = "claim-changed";
    if (protectedReason) {
      canClose = false;
    }
  }
  stopLiveScreencast(targetId);
  if (!canClose) {
    let ungrouped = false;
    if (item && !claim.opened && item.current() && tabObj && await isAgentGroupId(tabObj.groupId)) {
      const detached = await ungroupAttached([{ item, groupId: tabObj.groupId, windowId: tabObj.windowId }]);
      ungrouped = detached.length > 0;
    }
    if (attachedDebuggers.has(targetId) && chrome.debugger && typeof chrome.debugger.detach === "function") {
      try { await chrome.debugger.detach({ tabId: targetId }); } catch (err) { console.warn("[fmu] closeTab debugger detach skipped:", err && err.message ? err.message : err); }
    }
    attachedDebuggers.delete(targetId);
    debuggerLastUsedAt.delete(targetId);
    verifiedRendererTabs.delete(targetId);
    initializedRuntimeTabs.delete(targetId);
    if (item && !claim.opened && item.current()) {
      await releaseTabClaims([targetId], new Map([[targetId, claim]]));
    }
    if (sessionId) sessionTabs.delete(sessionId);
    for (const [sid, tid] of sessionTabs) {
      if (tid === targetId) sessionTabs.delete(sid);
    }
    return {
      id,
      result: {
        closed: false,
        keptUserTab: true,
        ungrouped,
        ...(protectedReason ? { protectedReason } : {})
      }
    };
  }
  const closed = await closeChromeTabIgnoringBeforeUnload(targetId, tabObj, force ? null : item.current);
  if (closed) {
    attachedDebuggers.delete(targetId);
    debuggerLastUsedAt.delete(targetId);
    verifiedRendererTabs.delete(targetId);
    initializedRuntimeTabs.delete(targetId);
    await releaseTabClaims([targetId], new Map([[targetId, claim]]));
    if (sessionId) sessionTabs.delete(sessionId);
    for (const [sid, tid] of sessionTabs) {
      if (tid === targetId) sessionTabs.delete(sid);
    }
  }
  return { id, result: { closed } };
}

export async function handleCloseAgentTabs(id, params) {
  clearPendingPreview();
  const { owner = "", groupTitle = "", agent = "", keepTabIds = [], tabIds: explicitTabIds = null, force = false, ledgerClaims = null } = params;
  await loadAgentTabClaims();
  if (Array.isArray(ledgerClaims) && ledgerClaims.length > 0) {
    await restoreTabClaims({ claims: ledgerClaims });
  }
  const keepSet = new Set(
    (Array.isArray(keepTabIds) ? keepTabIds : [])
      .map(v => Number(v))
      .filter(v => !Number.isNaN(v))
  );
  const explicitSet = Array.isArray(explicitTabIds)
    ? new Set(explicitTabIds.map(v => Number(v)).filter(v => !Number.isNaN(v)))
    : null;
  const matchesAgent = (claimAgent) => Boolean(
    agent && claimAgent && (claimAgent === agent || claimAgent.startsWith(`${agent}.`))
  );
  const claims = new Map(agentTabClaims);
  const watched = new Map();
  const targetIds = new Set(
    [...claims]
      .filter(([, c]) => {
        if (!c.opened) return false;
        if (agent) {
          if (!matchesAgent(c.agent)) return false;
          return !owner || !c.owner || c.owner === owner;
        }
        return !owner || c.owner === owner;
      })
      .map(([tabId]) => tabId)
  );
  if (!force) {
    for (const [tid, claim] of claims) {
      if (targetIds.has(tid) || !claim.opened) watched.set(tid, watchClaim(tid, claim));
    }
  }
  const ungroupIds = [];
  let liveTabIds = null;
  const liveTabById = new Map();
  const groupTitleById = new Map();
  if (chrome.tabs && typeof chrome.tabs.query === "function") {
    try {
      const allTabs = (await chrome.tabs.query({})) || [];
      liveTabIds = new Set(allTabs.filter(t => t && t.id !== undefined).map(t => t.id));
      for (const t of allTabs) {
        if (t && t.id !== undefined) liveTabById.set(t.id, { ...t });
      }
      if (chrome.tabGroups && typeof chrome.tabGroups.query === "function") {
        const allGroups = (await chrome.tabGroups.query({})) || [];
        for (const g of allGroups) {
          if (g && g.id !== undefined) groupTitleById.set(g.id, String(g.title || "").trim());
        }
        if (!agent) {
          const allowSubgroups = Boolean(groupTitle && groupTitle.includes(" · "));
          const matchingGroupIds = new Set();
          for (const g of allGroups) {
            const title = String((g && g.title) || "").trim();
            if (!title) continue;
            const matches = owner
              ? Boolean(groupTitle && (title === groupTitle || (allowSubgroups && title.startsWith(`${groupTitle} · `))))
              : isAgentGroupTitle(title);
            if (matches) matchingGroupIds.add(g.id);
          }
          if (matchingGroupIds.size > 0) {
            // Group membership alone never makes a tab closable: unclaimed tabs (human tabs dragged into an agent
            // group, or lost claims the ledger could not prove) stay put; attached human tabs are only ungrouped.
            for (const t of allTabs) {
              if (!t || t.id === undefined || !matchingGroupIds.has(t.groupId)) continue;
              const claim = agentTabClaims.get(t.id);
              if (!claim || claim.opened) continue;
              if (claim.userTouched || claim.keep) {
                if (!owner || !claim.owner || claim.owner === owner) ungroupIds.push(t.id);
              } else if (!owner || claim.owner === owner) {
                ungroupIds.push(t.id);
              }
            }
          }
        }
      }
      if (agent) {
        for (const t of allTabs) {
          if (!t || t.id === undefined) continue;
          const claim = agentTabClaims.get(t.id);
          if (claim && !claim.opened && matchesAgent(claim.agent) && (!owner || !claim.owner || claim.owner === owner)) {
            if (await isAgentGroupId(t.groupId)) ungroupIds.push(t.id);
          }
        }
      }
    } catch (err) {
      console.warn("[fmu] closeAgentTabs tab query skipped:", err && err.message ? err.message : err);
    }
  }
  if (explicitSet !== null) {
    for (const tid of Array.from(targetIds)) {
      if (!explicitSet.has(tid)) targetIds.delete(tid);
    }
  }
  let keptCount = 0;
  for (const tid of keepSet) {
    if (targetIds.delete(tid)) keptCount += 1;
  }
  const protectedTabs = [];
  if (!force) {
    for (const tid of Array.from(targetIds)) {
      let liveTab = liveTabById.get(tid) || null;
      if (chrome.tabs && typeof chrome.tabs.get === "function") {
        try { liveTab = await chrome.tabs.get(tid); } catch (_) { liveTab = liveTabById.get(tid) || null; }
      }
      if (liveTab) liveTabById.set(tid, liveTab);
      const freshClaim = agentTabClaims.get(tid) || null;
      const protectedReason = await getProtectedCloseReason(tid, liveTab, freshClaim)
        || (!watched.get(tid).current() ? "claim-changed" : "");
      if (protectedReason) {
        targetIds.delete(tid);
        keptCount += 1;
        protectedTabs.push({ tabId: tid, reason: protectedReason });
      }
    }
  }
  const filteredUngroupIds = ungroupIds.filter(tid => !keepSet.has(tid) && (explicitSet === null || explicitSet.has(tid)));
  const tabIds = [...targetIds];
  const closedAt = Date.now();
  const removals = await Promise.allSettled(tabIds.map(tid =>
    closeChromeTabIgnoringBeforeUnload(tid, liveTabById.get(tid) || null, force ? null : watched.get(tid).current)
  ));
  const closedIds = [];
  const closedTabs = [];
  for (let i = 0; i < tabIds.length; i++) {
    const tid = tabIds[i];
    const ok = removals[i] && removals[i].status === "fulfilled" && Boolean(removals[i].value);
    if (!ok && !force && !watched.get(tid).current()) {
      keptCount += 1;
      protectedTabs.push({ tabId: tid, reason: "claim-changed" });
    }
    if (ok) {
      closedIds.push(tid);
      const snap = liveTabById.get(tid);
      if (snap) {
        closedTabs.push({
          tabId: tid,
          url: String(snap.url || snap.pendingUrl || ""),
          title: String(snap.title || ""),
          groupTitle: (snap.groupId !== undefined && snap.groupId >= 0) ? (groupTitleById.get(snap.groupId) || "") : "",
          bucket: "B",
          reason: "close-agent-tabs",
          closedAt
        });
      }
      attachedDebuggers.delete(tid);
      debuggerLastUsedAt.delete(tid);
      verifiedRendererTabs.delete(tid);
      initializedRuntimeTabs.delete(tid);
    }
  }
  if (closedTabs.length > 0) {
    pushBridgeEvent({ type: "tabsReaped", tabs: closedTabs });
  }
  let ungroupedCount = 0;
  if (filteredUngroupIds.length && !force) {
    const attached = [];
    for (const tid of filteredUngroupIds) {
      const item = watched.get(tid);
      if (!item || item.claim.opened) continue;
      const { groupId, windowId } = liveTabById.get(tid);
      attached.push({ item, groupId, windowId });
    }
    ungroupedCount = (await ungroupAttached(attached)).length;
  } else if (filteredUngroupIds.length && typeof chrome.tabs.ungroup === "function") {
    try {
      markFmuGroupingTabs(filteredUngroupIds);
      await chrome.tabs.ungroup(filteredUngroupIds);
      ungroupedCount = filteredUngroupIds.length;
    } catch (err) {
      console.warn("[fmu] closeAgentTabs ungroup skipped:", err && err.message ? err.message : err);
    }
  }
  const closedIdSet = new Set(closedIds);
  const pruneIds = [...closedIds];
  if (liveTabIds) {
    for (const tid of claims.keys()) {
      if (!liveTabIds.has(tid) && !pendingGroupChecks.has(tid)) pruneIds.push(tid);
    }
  }
  await releaseTabClaims(pruneIds, claims);
  for (const [sid, tid] of sessionTabs) {
    if (closedIdSet.has(tid)) sessionTabs.delete(sid);
  }
  if (!owner && !agent && keepSet.size === 0 && explicitSet === null && protectedTabs.length === 0) sessionGroups.clear();
  return {
    id,
    result: {
      tabIds: closedIds,
      closedCount: closedIds.length,
      keptCount,
      ungroupedCount,
      protectedTabs,
      closedTabs
    }
  };
}

export async function handleRetireOwner(id, params) {
  const { owner, titles = [], before = 0 } = params;
  await loadAgentTabClaims();
  const cutoff = Number(before) || 0;
  // Snapshot before the first lookup. A touch mutates a claim in place, while a
  // new binding replaces it even when the owner and timestamp are identical.
  const owned = [];
  for (const [tid, claim] of agentTabClaims) {
    if (claim.owner !== owner || (cutoff && Number(claim.lastUsedAt || 0) > cutoff)) continue;
    const item = watchClaim(tid, claim);
    owned.push({ tid, claim, current: () => item.current() && !isTabInFlight(tid) });
  }
  const isBlank = url => !url || url === "about:blank" || url.startsWith("chrome://newtab");
  const canRemove = tab => !tab.active && !tab.pinned && !tab.audible && isBlank(tab.url) && isBlank(tab.pendingUrl);
  const blanks = [];
  const ungroup = [];
  const release = [];
  const drop = [];
  for (const item of owned) {
    const { tid, claim, current } = item;
    try {
      const t = await chrome.tabs.get(tid);
      if (!current()) continue;
      if (claim.opened) {
        if (canRemove(t)) blanks.push({ item, windowId: t.windowId, groupId: t.groupId });
        else if (!isBlank(t.url || t.pendingUrl)) release.push(item);
      } else if (await isAgentGroupId(t.groupId)) {
        ungroup.push({ item, groupId: t.groupId, windowId: t.windowId });
      } else {
        drop.push(item);
      }
    } catch (_) {
      drop.push(item);
    }
  }
  let closedCount = 0;
  await Promise.allSettled(blanks.map(async ({ item, windowId, groupId }) => {
    const live = await chrome.tabs.get(item.tid);
    if (!item.current() || live.windowId !== windowId || live.groupId !== groupId || !canRemove(live)) return;
    // Passing the checked blank avoids another await between validation and remove.
    if (await closeChromeTabIgnoringBeforeUnload(item.tid, live)) {
      closedCount++;
      drop.push(item);
    }
  }));
  if (ungroup.length) drop.push(...await ungroupAttached(ungroup));
  let changed = false;
  for (const { tid, current } of drop) {
    if (current()) changed = agentTabClaims.delete(tid) || changed;
  }
  for (const { tid, claim, current } of release) {
    if (!current()) continue;
    agentTabClaims.set(tid, { ...normalizeClaimRecord(claim), owner: "", opened: true, agent: claim.agent || "" });
    changed = true;
  }
  if (changed) await saveAgentTabClaims();
  let collapsed = 0;
  for (const title of titles) {
    for (const g of await chrome.tabGroups.query({ title })) {
      try {
        await chrome.tabGroups.update(g.id, { collapsed: true });
        collapsed += 1;
      } catch (err) {
        console.warn("[fmu] closeTabGroup collapse skipped:", err && err.message ? err.message : err);
      }
    }
    sessionGroups.delete(title);
  }
  return { id, result: { closedCount, collapsed } };
}

export async function handleSetCleanupPolicy(id, params) {
  if (params && params.policy && typeof params.policy === "object") {
    extState.lastCleanupPolicy = mergeCleanupPolicy(params.policy);
  } else if (params && typeof params === "object") {
    extState.lastCleanupPolicy = mergeCleanupPolicy(params);
  }
  if (params && params.ownerActivity && typeof params.ownerActivity === "object") {
    extState.lastOwnerActivityMs = new Map(
      Object.entries(params.ownerActivity).map(([k, v]) => [String(k), Number(v) || 0])
    );
  }
  return { id, result: { ok: true, policy: extState.lastCleanupPolicy } };
}

export async function handleSetTabKeep(id, params, requireCurrent) {
  const targetId = Number(params.tabId);
  if (!Number.isFinite(targetId) || targetId <= 0) {
    throw new Error("setTabKeep requires a valid numeric 'tabId'");
  }
  await loadAgentTabClaims();
  requireCurrent?.();
  const prev = agentTabClaims.get(targetId);
  const nextKeep = params.keep !== undefined ? Boolean(params.keep) : true;
  const nextReason = nextKeep ? String(params.reason || params.keepReason || (prev && prev.keepReason) || "handoff") : "";
  const nextEphemeral = params.ephemeral !== undefined ? Boolean(params.ephemeral) : (nextKeep ? false : Boolean(prev && prev.ephemeral));
  const nextKeepExpiresAt = nextKeep ? keepExpiryFor(nextReason, params.keepTtlSec) : 0;
  if (prev) {
    prev.keep = nextKeep;
    prev.keepReason = nextReason;
    prev.keepExpiresAt = nextKeepExpiresAt;
    prev.ephemeral = nextEphemeral;
    prev.lastUsedAt = Date.now();
    await saveAgentTabClaims();
  } else {
    await claimTab(targetId, String(params.owner || ""), false, "", {
      keep: nextKeep,
      keepReason: nextReason,
      keepTtlSec: params.keepTtlSec,
      ephemeral: nextEphemeral
    });
  }
  return { id, result: { ok: true, tabId: targetId, keep: nextKeep, keepReason: nextReason, keepExpiresAt: nextKeepExpiresAt, ephemeral: nextEphemeral } };
}

export async function handleSetTabMuted(id, params, requireCurrent) {
  const targetId = Number(params.tabId);
  if (!Number.isFinite(targetId) || targetId <= 0) {
    throw new Error("setTabMuted requires a valid numeric 'tabId'");
  }
  const nextMuted = params.muted !== undefined ? Boolean(params.muted) : true;
  if (!chrome.tabs || typeof chrome.tabs.update !== "function") {
    throw new Error("chrome.tabs.update API unavailable");
  }
  const updated = await chrome.tabs.update(targetId, { muted: nextMuted });
  await loadAgentTabClaims();
  requireCurrent?.();
  const prev = agentTabClaims.get(targetId);
  const nextAllowAudio = !nextMuted;
  if (prev) {
    prev.allowAudio = nextAllowAudio;
    prev.autoMuted = false;
    prev.lastUsedAt = Date.now();
    await saveAgentTabClaims();
  } else if (nextAllowAudio) {
    await claimTab(targetId, String(params.owner || ""), false, "", {
      allowAudio: true,
      autoMuted: false
    });
  }
  const effectiveMuted = (updated && updated.mutedInfo && typeof updated.mutedInfo.muted === "boolean")
    ? updated.mutedInfo.muted
    : nextMuted;
  return {
    id,
    result: {
      ok: true,
      tabId: targetId,
      muted: Boolean(effectiveMuted),
      allowAudio: nextAllowAudio
    }
  };
}

export async function handleReopenTab(id, params) {
  const rawUrl = String(params.url || "").trim();
  if (!rawUrl) {
    throw new Error("reopenTab requires a non-empty 'url'");
  }
  const navUrl = normalizeNavUrl(rawUrl);
  const active = params.active !== false;
  const tab = await chrome.tabs.create({ url: navUrl, active });
  if (tab && tab.id !== undefined) {
    await claimTab(tab.id, "", false, "", { userTouched: true, keep: true, keepReason: "reopened" });
  }
  return {
    id,
    result: {
      ok: true,
      tabId: tab ? tab.id : null,
      windowId: tab ? tab.windowId : null,
      url: (tab && (tab.pendingUrl || tab.url)) || navUrl
    }
  };
}

export async function handleCloseTabGroup(id, params) {
  const { sessionName = "Agent" } = params;
  const groups = await chrome.tabGroups.query({ title: sessionName });
  let closedCount = 0;
  for (const g of groups) {
    const tabs = await chrome.tabs.query({ groupId: g.id });
    const ids = tabs.map(t => t.id).filter(Boolean);
    if (ids.length) {
      const results = await Promise.allSettled(ids.map(tid => closeChromeTabIgnoringBeforeUnload(tid)));
      closedCount += results.filter(r => r.status === "fulfilled" && Boolean(r.value)).length;
    }
  }
  sessionGroups.delete(sessionName);
  return { id, result: { closedCount } };
}
