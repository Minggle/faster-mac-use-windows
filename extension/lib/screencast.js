// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import { attachedDebuggers, removedTabIds, extState, pushBridgeEvent } from "./state.js";
import { ensureDebuggerAndFocusEmulation, sendDebuggerCommand } from "./debugger.js";

export function stopLiveScreencast(tabId = undefined) {
  clearPendingPreview(tabId);
  const cancelsDesired = (
    tabId === undefined
    || tabId === extState.desiredScreencastTabId
    || (tabId === extState.activeScreencastTabId && extState.desiredScreencastTabId === null)
  );
  let stopGen = extState.screencastGeneration;
  if (cancelsDesired) {
    stopGen = ++extState.screencastGeneration;
    extState.desiredScreencastTabId = null;
    if (extState.screencastIdleTimer) {
      clearTimeout(extState.screencastIdleTimer);
      extState.screencastIdleTimer = null;
    }
  }
  const targetId = tabId !== undefined ? tabId : extState.activeScreencastTabId;
  extState.screencastTransitionChain = extState.screencastTransitionChain
    .catch(() => {})
    .then(async () => {
      const idToStop = tabId !== undefined ? tabId : (targetId || extState.activeScreencastTabId);
      if (cancelsDesired && extState.screencastGeneration !== stopGen) {
        if (idToStop && idToStop !== extState.activeScreencastTabId && attachedDebuggers.has(idToStop)) {
          await chrome.debugger.sendCommand({ tabId: idToStop }, "Page.stopScreencast", {}).catch(() => {});
        }
        return;
      }
      if (idToStop && attachedDebuggers.has(idToStop)) {
        await chrome.debugger.sendCommand({ tabId: idToStop }, "Page.stopScreencast", {}).catch(() => {});
      }
      if (tabId === undefined) {
        if (cancelsDesired && extState.screencastGeneration === stopGen) {
          extState.activeScreencastTabId = null;
        }
      } else if (extState.activeScreencastTabId === tabId && (!cancelsDesired || extState.screencastGeneration === stopGen)) {
        extState.activeScreencastTabId = null;
      }
    });
  return extState.screencastTransitionChain;
}

export async function startLiveScreencast(tabId) {
  if (!tabId) return;
  clearPendingPreview();
  const myGen = ++extState.screencastGeneration;
  extState.desiredScreencastTabId = tabId;
  if (extState.screencastIdleTimer) {
    clearTimeout(extState.screencastIdleTimer);
  }
  extState.screencastIdleTimer = setTimeout(() => {
    extState.screencastIdleTimer = null;
    if (myGen === extState.screencastGeneration) {
      void stopLiveScreencast();
    }
  }, 12000);
  if (extState.screencastIdleTimer && typeof extState.screencastIdleTimer.unref === "function") {
    extState.screencastIdleTimer.unref();
  }
  try {
    await ensureDebuggerAndFocusEmulation(tabId);
  } catch (_) {
    if (myGen === extState.screencastGeneration && extState.desiredScreencastTabId === tabId) {
      extState.desiredScreencastTabId = null;
      if (extState.screencastIdleTimer) {
        clearTimeout(extState.screencastIdleTimer);
        extState.screencastIdleTimer = null;
      }
      if (extState.activeScreencastTabId) {
        const orphanTabId = extState.activeScreencastTabId;
        const cleanup = extState.screencastTransitionChain
          .catch(() => {})
          .then(async () => {
            if (myGen !== extState.screencastGeneration) return;
            const prevId = extState.activeScreencastTabId || orphanTabId;
            if (prevId && attachedDebuggers.has(prevId)) {
              await chrome.debugger.sendCommand({ tabId: prevId }, "Page.stopScreencast", {}).catch(() => {});
            }
            if (myGen === extState.screencastGeneration) {
              extState.activeScreencastTabId = null;
            }
          });
        extState.screencastTransitionChain = cleanup;
        await cleanup;
      }
    }
    return;
  }
  if (myGen !== extState.screencastGeneration) return;
  const transition = extState.screencastTransitionChain
    .catch(() => {})
    .then(async () => {
      if (myGen !== extState.screencastGeneration) return;
      if (extState.activeScreencastTabId && extState.activeScreencastTabId !== tabId) {
        const prevTabId = extState.activeScreencastTabId;
        extState.activeScreencastTabId = null;
        if (attachedDebuggers.has(prevTabId)) {
          await chrome.debugger.sendCommand({ tabId: prevTabId }, "Page.stopScreencast", {}).catch(() => {});
        }
      }
      if (myGen !== extState.screencastGeneration) return;
      if (extState.activeScreencastTabId === tabId) return;
      try {
        await chrome.debugger.sendCommand({ tabId }, "Page.startScreencast", {
          format: "jpeg",
          quality: 66,
          maxWidth: 1440,
          maxHeight: 900,
          everyNthFrame: 1
        });
      } catch (_) {
        if (myGen === extState.screencastGeneration && extState.activeScreencastTabId === tabId) {
          extState.activeScreencastTabId = null;
        }
        return;
      }
      if (myGen !== extState.screencastGeneration) {
        if (attachedDebuggers.has(tabId)) {
          await chrome.debugger.sendCommand({ tabId }, "Page.stopScreencast", {}).catch(() => {});
        }
        return;
      }
      extState.activeScreencastTabId = tabId;
    });
  extState.screencastTransitionChain = transition;
  await transition;
}

export async function captureViewportPreview(tabId, maxWidth = 1440, expectedPreviewGen = null, timeoutMs = 650) {
  if (!tabId || removedTabIds.has(tabId)) return null;
  const isStale = () => (
    removedTabIds.has(tabId)
    || (expectedPreviewGen !== null && expectedPreviewGen !== extState.previewGeneration)
  );
  if (isStale()) return null;
  let timedOut = false;
  let timeoutTimer = null;
  const work = (async () => {
    await ensureDebuggerAndFocusEmulation(tabId);
    if (isStale() || timedOut) return null;
    let pageX = 0;
    let pageY = 0;
    let vw = 1280;
    let vh = 800;
    try {
      const metrics = await sendDebuggerCommand(tabId, "Page.getLayoutMetrics", {});
      const vp = (metrics && (metrics.cssVisualViewport || metrics.visualViewport)) || null;
      if (vp && Number(vp.clientWidth) > 80 && Number(vp.clientHeight) > 60) {
        pageX = Math.max(0, Number(vp.pageX || 0));
        pageY = Math.max(0, Number(vp.pageY || 0));
        vw = Math.round(Number(vp.clientWidth));
        vh = Math.round(Number(vp.clientHeight));
      }
    } catch (err) {
      console.warn("[fmu] getLayoutMetrics failed, using default viewport:", err && err.message ? err.message : err);
    }
    if (isStale() || timedOut) return null;
    const scale = Math.min(1, Math.max(0.25, maxWidth / Math.max(320, vw)));
    const shot = await sendDebuggerCommand(tabId, "Page.captureScreenshot", {
      format: "jpeg",
      quality: 68,
      optimizeForSpeed: true,
      clip: {
        x: pageX,
        y: pageY,
        width: vw,
        height: vh,
        scale
      }
    });
    if (isStale() || timedOut) return null;
    if (shot && typeof shot.data === "string" && shot.data.length > 64) {
      extState.lastScreencastPushAt = Date.now();
      return { jpeg: shot.data, vw, vh };
    }
    return null;
  })().catch(() => null);
  const timeout = new Promise((resolve) => {
    timeoutTimer = setTimeout(() => {
      timedOut = true;
      resolve(null);
    }, timeoutMs);
    if (timeoutTimer && typeof timeoutTimer.unref === "function") timeoutTimer.unref();
  });
  try {
    return await Promise.race([work, timeout]);
  } finally {
    if (timeoutTimer) clearTimeout(timeoutTimer);
  }
}

export function clearPendingPreview(tabId = undefined) {
  if (tabId !== undefined && extState.pendingPreviewTabId !== null && extState.pendingPreviewTabId !== tabId) {
    return;
  }
  extState.previewGeneration += 1;
  extState.pendingPreviewTabId = null;
  if (tabId === undefined || extState.inFlightPreviewTabId === tabId) {
    extState.inFlightPreviewTabId = null;
  }
  if (extState.pendingPreviewTimer) {
    clearTimeout(extState.pendingPreviewTimer);
    extState.pendingPreviewTimer = null;
  }
}

const PREVIEW_THROTTLE_MS = 500;

export function scheduleAsyncPreviewPush(tabId, delayMs = 30) {
  if (!tabId || removedTabIds.has(tabId)) return;
  if (extState.pendingPreviewTabId !== null && extState.pendingPreviewTabId !== tabId) {
    clearPendingPreview();
  } else if (
    extState.pendingPreviewTabId === tabId
    && (extState.pendingPreviewTimer !== null || extState.inFlightPreviewTabId === tabId)
  ) {
    return;
  }
  const lastAt = extState.lastPreviewPushByTab.get(tabId) || 0;
  const elapsed = Date.now() - lastAt;
  const effectiveDelay = elapsed < PREVIEW_THROTTLE_MS
    ? Math.max(delayMs, PREVIEW_THROTTLE_MS - elapsed)
    : delayMs;
  const myPreviewGen = ++extState.previewGeneration;
  extState.pendingPreviewTabId = tabId;
  extState.pendingPreviewTimer = setTimeout(async () => {
    extState.pendingPreviewTimer = null;
    if (myPreviewGen !== extState.previewGeneration || removedTabIds.has(tabId)) return;
    extState.inFlightPreviewTabId = tabId;
    let prev = null;
    try {
      prev = await captureViewportPreview(tabId, 1440, myPreviewGen, 1200);
    } finally {
      if (extState.inFlightPreviewTabId === tabId) extState.inFlightPreviewTabId = null;
    }
    if (myPreviewGen !== extState.previewGeneration || removedTabIds.has(tabId)) return;
    if (extState.pendingPreviewTabId === tabId) extState.pendingPreviewTabId = null;
    if (prev && prev.jpeg) {
      extState.lastPreviewPushByTab.set(tabId, Date.now());
      pushBridgeEvent({
        type: "screencastFrame",
        tabId,
        data: prev.jpeg,
        vw: prev.vw,
        vh: prev.vh,
        ts: Date.now()
      });
    }
  }, effectiveDelay);
  if (extState.pendingPreviewTimer && typeof extState.pendingPreviewTimer.unref === "function") {
    extState.pendingPreviewTimer.unref();
  }
}
