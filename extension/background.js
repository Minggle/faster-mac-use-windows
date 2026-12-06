// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
const DEFAULT_RELAY_URL = "ws://127.0.0.1:19222/ext";
let relayUrl = DEFAULT_RELAY_URL;
let ws = null;
let isConnecting = false;
let reconnectTimer = null;
const sessionGroups = new Map();
const ensureAgentGroupChains = new Map();
const sessionTabs = new Map();
const attachedDebuggers = new Set();
const debuggerLastUsedAt = new Map();
const verifiedRendererTabs = new Map();
const IDLE_DEBUGGER_DETACH_MS = 5 * 60 * 1000;
const initializedRuntimeTabs = new Map();
const STRICT_CSP_HOSTS_KEY = "fmuStrictCspHosts";
const strictCspHosts = new Set();
let strictCspHostsLoaded = null;
const attachingDebuggers = new Map();
const pendingNetRequests = new Map();
const capturingNetworkTabs = new Map();
const cdpEventTabs = new Set();
const capturePendingRequests = new Map();
const recentJsonHintUrls = new Map();
const CAPTURE_STATIC_EXT_RE = /\.(?:js|mjs|cjs|css|map|png|jpe?g|gif|webp|svg|ico|bmp|avif|woff2?|ttf|eot|otf|mp4|webm|m4s|m3u8|mp3|ogg|wav|pdf|zip|wasm)(?:[?#]|$)/i;
let cachedRuntimeJs = "";
let cachedRuntimeVersion = "";
let activeScreencastTabId = null;
let desiredScreencastTabId = null;
let screencastGeneration = 0;
let screencastTransitionChain = Promise.resolve();
let screencastIdleTimer = null;
let lastScreencastPushAt = 0;
let pendingPreviewTimer = null;
let pendingPreviewTabId = null;
let previewGeneration = 0;
let navGenSeq = 0;
const tabNavGenerations = new Map();
const removedTabIds = new Set();

function currentTabNavGeneration(tabId) {
  let gen = tabNavGenerations.get(tabId);
  if (!gen) {
    gen = ++navGenSeq;
    tabNavGenerations.set(tabId, gen);
  }
  return gen;
}

function bumpTabNavGeneration(tabId) {
  const next = ++navGenSeq;
  tabNavGenerations.set(tabId, next);
  return next;
}

function clearTabNavGeneration(tabId) {
  tabNavGenerations.delete(tabId);
}

const AGENT_TAB_CLAIMS_KEY = "fmuAgentTabClaims";
const AGENT_GROUP_TITLES_KEY = "fmuAgentGroupTitles";
const AGENT_GROUP_TITLE_RE = /^(?:(?:🤖\s*)?Agent(?:$|\s)|(?:Devin|Codex|Claude|Antigravity|Gemini|Cursor|DeepSeek|OpenCode|Goose|Amp)(?:$|\s+\d+$| · ))/;
const agentTabClaims = new Map();
const agentGroupTitles = new Set();
let agentTabClaimsLoaded = null;
const lastActiveTabByWindow = new Map();
const agentActionRestoreTab = new Map();
const fmuRestoringTabIds = new Set();
const fmuSuppressTouchUntil = new Map();
const fileChooserInterceptSeq = new Map();
const fmuGroupingUntil = new Map();
const inFlightRpcCounts = new Map();
const lastClaimTouchSavedAt = new Map();
const CLAIM_TOUCH_SAVE_INTERVAL_MS = 30000;
const DEFAULT_CLEANUP_POLICY = {
  mode: "safe-reap",
  blankIdleSec: 180,
  parkIdleSec: 1200,
  reapIdleSec: 3600,
  handoffCollapseIdleSec: 1800,
  maxIdleAgentTabs: 12
};
let lastCleanupPolicy = { ...DEFAULT_CLEANUP_POLICY };
let lastOwnerActivityMs = new Map();
let lastAutoSweepAt = 0;
let activeSweepPromise = null;
const swStartedAt = Date.now();
const BLANK_OR_ERROR_URL_RE = /^(?:$|about:blank|chrome:\/\/newtab\/?|chrome-error:\/\/|edge:\/\/newtab\/?)/i;
const PROTECTED_AUTH_URL_RE = /(?:^https?:\/\/(?:passwords\.google\.com|accounts\.google\.com|id\.[^/]+|identity\.[^/]+|auth\.[^/]+|login\.[^/]+|signin\.[^/]+|sso\.[^/]+)\/|(?:\/|[?&#])(?:log[-_]?in|sign[-_]?in|oauth2?|authorize|sso|2fa|mfa|otp|challenge|captcha|verify|password|reset[-_]?password|forgot[-_]?password|change[-_]?password|checkout|pay(?:ment|wall)?|billing|cart|register|enroll|newlogin)(?:[/?#=&_-]|$))/i;
const PROTECTED_AUTH_TITLE_RE = /(?:\b(?:log\s*in|sign\s*in|two[- ]factor|2fa|verification\s+code|reset\s+password|forgot(?:\s+your)?\s+password|change\s+password|password\s+manager|checkout|payment|captcha|verify\s+you\s+are\s+human|security\s+check)\b|登录|登入|安全验证|找回密码|重置密码|修改密码|结算|支付)/i;
const PROTECTED_WORK_HOST_RE = /(?:^|\.)(?:colab\.research\.google\.com|vscode\.dev|github\.dev|codespaces\.new|figma\.com|docs\.google\.com|sheets\.google\.com|slides\.google\.com|notion\.so|overleaf\.com|replit\.com|codesandbox\.io|stackblitz\.com)$/i;
const PROTECTED_WORK_PATH_RE = /(?:\/notebooks\/|\/lab\/tree\/|^\/code\/)/i;

const AGENT_DOWNLOAD_HOLD_MS = 12000;
const AGENT_DOWNLOAD_POST_COMPLETE_MS = 1500;
const AGENT_DOWNLOAD_MAX_BYTES = 50 * 1024 * 1024;
const AGENT_DOWNLOAD_INLINE_MAX_BYTES = 4 * 1024 * 1024;
const AGENT_DOWNLOAD_CHUNK_BYTES = 3 * 1024 * 1024;
const AGENT_DOWNLOAD_STREAM_MAX_BYTES = 2 * 1024 * 1024 * 1024;
const AGENT_NETWORK_URL_TTL_MS = 60000;
const RECENT_CLOSED_AGENT_URL_TTL_MS = 30000;
const agentTabUrls = new Map();
const recentClosedAgentUrls = new Map();
const recentAgentNetworkUrls = new Map();
const recentTabPostUrls = new Map();
const activeAgentDownloadIds = new Set();
const fetchEnabledTabs = new Set();
const closingTabIds = new Set();
const navigatingTabIds = new Set();
const recentlyActivatedTabIds = new Set();
const pendingBridgeAcks = new Map();
let bridgeAckSeq = 0;
let inFlightAgentDownloadActions = 0;
let downloadUiSuppressed = false;
let downloadUiHoldUntil = 0;
let downloadUiRestoreTimer = null;
let agentTabUrlsHydrated = false;

const BLOB_REVOKE_DEFER_SCRIPT = `(() => {
  try {
    if (window.__fmuBlobRevokeHooked) return;
    window.__fmuBlobRevokeHooked = true;
    if (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      const orig = URL.revokeObjectURL.bind(URL);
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
          try { orig(u); } catch (_) {}
        }, 15000);
        pendingRevokes.set(u, { orig, timer });
      };
      window.__fmuReleaseBlob = function(u) {
        try {
          if (window.__fmuBlobCache) window.__fmuBlobCache.delete(u);
          if (window.__fmuActiveBlobReads) window.__fmuActiveBlobReads.delete(u);
          const pending = pendingRevokes.get(u);
          if (pending) {
            if (pending.timer) clearTimeout(pending.timer);
            pendingRevokes.delete(u);
            try { pending.orig(u); } catch (_) {}
          }
        } catch (_) {}
      };
      URL.revokeObjectURL = function(u) {
        if (typeof u === "string" && u.startsWith("blob:")) {
          scheduleDeferredRevoke(u);
          return;
        }
        return orig(u);
      };
    }
  } catch (_) {}
})();`;

function registrableSiteKey(host) {
  const h = String(host || "").trim().toLowerCase().replace(/\.+$/, "");
  if (!h || h === "localhost" || /^\d+(?:\.\d+){3}$/.test(h) || h.includes(":")) return h;
  const parts = h.split(".").filter(Boolean);
  if (parts.length <= 2) return h;
  const lastTwo = parts.slice(-2).join(".");
  if (/^(?:co|com|org|net|gov|edu|ac)\.[a-z]{2}$/.test(lastTwo) && parts.length >= 3) {
    return parts.slice(-3).join(".");
  }
  return lastTwo;
}

function extractUrlOriginInfo(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s) return { url: "", origin: "", host: "", site: "" };
  const unwrapped = s.startsWith("blob:") ? s.slice(5) : s;
  try {
    const u = new URL(unwrapped);
    if (u.protocol === "http:" || u.protocol === "https:") {
      const host = (u.hostname || "").toLowerCase();
      return {
        url: s,
        origin: u.origin.toLowerCase(),
        host,
        site: registrableSiteKey(host)
      };
    }
  } catch (_) {}
  return { url: s, origin: "", host: "", site: "" };
}

function rememberAgentTabUrl(tabId, rawUrl) {
  if (tabId === undefined || tabId === null) return;
  const info = extractUrlOriginInfo(rawUrl);
  if (!info.url || info.url === "about:blank") return;
  agentTabUrls.set(Number(tabId), { ...info, updatedAt: Date.now() });
}

function rememberClosedAgentTabUrl(tabId, info) {
  if (!info || !info.url) return;
  const now = Date.now();
  recentClosedAgentUrls.set(`${tabId}:${info.url}`, { ...info, tabId: Number(tabId), closedAt: now });
  if (recentClosedAgentUrls.size > 64) {
    for (const [k, rec] of recentClosedAgentUrls) {
      if (!rec || now - rec.closedAt > RECENT_CLOSED_AGENT_URL_TTL_MS) {
        recentClosedAgentUrls.delete(k);
      }
    }
  }
}

function rememberAgentNetworkUrl(tabId, rawUrl) {
  const u = String(rawUrl || "").trim();
  if (!u || tabId === undefined || tabId === null) return;
  if (!/^https?:\/\//i.test(u) && !u.startsWith("blob:") && !u.startsWith("data:")) return;
  const now = Date.now();
  recentAgentNetworkUrls.set(u, { tabId: Number(tabId), ts: now });
  if (recentAgentNetworkUrls.size > 256) {
    for (const [k, rec] of recentAgentNetworkUrls) {
      if (!rec || now - rec.ts > AGENT_NETWORK_URL_TTL_MS) {
        recentAgentNetworkUrls.delete(k);
      }
    }
    while (recentAgentNetworkUrls.size > 256) {
      const oldest = recentAgentNetworkUrls.keys().next().value;
      if (oldest === undefined) break;
      recentAgentNetworkUrls.delete(oldest);
    }
  }
}

async function hydrateAgentTabUrlsFromClaims() {
  agentTabUrlsHydrated = true;
  try {
    await loadAgentTabClaims();
    if (!chrome.tabs || typeof chrome.tabs.query !== "function") return;
    const allTabs = (await chrome.tabs.query({})) || [];
    for (const t of allTabs) {
      if (!t || t.id === undefined) continue;
      const u = String(t.url || t.pendingUrl || "");
      if (!u || u === "about:blank") continue;
      if (agentTabClaims.has(t.id) || (await isAgentGroupId(t.groupId))) {
        rememberAgentTabUrl(t.id, u);
      }
    }
  } catch (_) {}
}

function rememberRecentPostUrl(rawUrl) {
  const u = String(rawUrl || "").trim();
  if (!u) return;
  const now = Date.now();
  recentTabPostUrls.set(u, now);
  if (recentTabPostUrls.size > 64) {
    for (const [k, ts] of recentTabPostUrls) {
      if (now - ts > 30000) recentTabPostUrls.delete(k);
    }
  }
}

function isRecentPostUrl(rawUrl) {
  const u = String(rawUrl || "").trim();
  if (!u) return false;
  const ts = recentTabPostUrls.get(u);
  return Boolean(ts && (Date.now() - ts) < 30000);
}

function setDownloadUiEnabled(enabled) {
  const wantSuppressed = !enabled;
  if (downloadUiSuppressed === wantSuppressed) return;
  if (!chrome.downloads) return;
  try {
    if (typeof chrome.downloads.setUiOptions === "function") {
      downloadUiSuppressed = wantSuppressed;
      const res = chrome.downloads.setUiOptions({ enabled: Boolean(enabled) });
      if (res && typeof res.catch === "function") {
        res.catch(() => {
          if (downloadUiSuppressed === wantSuppressed) {
            downloadUiSuppressed = !wantSuppressed;
          }
        });
      }
      return;
    }
    if (typeof chrome.downloads.setShelfEnabled === "function") {
      chrome.downloads.setShelfEnabled(Boolean(enabled));
      downloadUiSuppressed = wantSuppressed;
    }
  } catch (_) {}
}

function clearDownloadUiRestoreTimer() {
  if (downloadUiRestoreTimer) {
    clearTimeout(downloadUiRestoreTimer);
    downloadUiRestoreTimer = null;
  }
}

function isAgentDownloadWindowActive() {
  return inFlightAgentDownloadActions > 0 || activeAgentDownloadIds.size > 0 || Date.now() < downloadUiHoldUntil;
}

function restoreDownloadUiIfIdle() {
  clearDownloadUiRestoreTimer();
  if (inFlightAgentDownloadActions > 0 || activeAgentDownloadIds.size > 0) return;
  const remaining = downloadUiHoldUntil - Date.now();
  if (remaining > 0) {
    downloadUiRestoreTimer = setTimeout(() => restoreDownloadUiIfIdle(), remaining);
    return;
  }
  setDownloadUiEnabled(true);
  void disableAllFetchInterception();
}

function scheduleDownloadUiRestore(minDelayMs = 0) {
  clearDownloadUiRestoreTimer();
  if (inFlightAgentDownloadActions > 0 || activeAgentDownloadIds.size > 0) return;
  const delay = Math.max(0, minDelayMs, downloadUiHoldUntil - Date.now());
  if (delay === 0) {
    setDownloadUiEnabled(true);
    void disableAllFetchInterception();
  } else {
    downloadUiRestoreTimer = setTimeout(() => restoreDownloadUiIfIdle(), delay);
  }
}

function beginAgentDownloadAction(tabId, rawUrl = "") {
  if (tabId !== undefined && tabId !== null && rawUrl) {
    rememberAgentTabUrl(tabId, rawUrl);
  }
  inFlightAgentDownloadActions += 1;
  clearDownloadUiRestoreTimer();
  setDownloadUiEnabled(false);
  if (tabId !== undefined && tabId !== null && attachedDebuggers.has(tabId)) {
    void enableFetchDownloadInterception(tabId);
  }
}

function endAgentDownloadAction(holdMs = AGENT_DOWNLOAD_HOLD_MS) {
  inFlightAgentDownloadActions = Math.max(0, inFlightAgentDownloadActions - 1);
  if (holdMs > 0) {
    downloadUiHoldUntil = Math.max(downloadUiHoldUntil, Date.now() + holdMs);
  }
  scheduleDownloadUiRestore();
}

function findMatchingAgentNetworkTabId(item) {
  if (!item || typeof item !== "object") return null;
  const now = Date.now();
  for (const raw of [item.finalUrl, item.url]) {
    const u = String(raw || "").trim();
    if (!u) continue;
    const rec = recentAgentNetworkUrls.get(u);
    if (rec && (now - rec.ts) < AGENT_NETWORK_URL_TTL_MS) {
      return rec.tabId;
    }
  }
  return null;
}

function findMatchingAgentTabId(item) {
  if (!item || typeof item !== "object") return null;
  const netTabId = findMatchingAgentNetworkTabId(item);
  if (netTabId !== null) return netTabId;
  const refCand = extractUrlOriginInfo(item.referrer);
  const finalCand = extractUrlOriginInfo(item.finalUrl);
  const urlCand = extractUrlOriginInfo(item.url);
  const candidates = [refCand, finalCand, urlCand];
  const siteCandidates = [refCand];
  if (String(item.url || "").trim().toLowerCase().startsWith("blob:")) {
    siteCandidates.push(urlCand);
  }
  let hostFallback = null;
  let siteFallback = null;
  const scanEntry = (tid, tabInfo) => {
    if (!tabInfo) return null;
    for (const cand of candidates) {
      if (tabInfo.origin && cand.origin && tabInfo.origin === cand.origin) return tid;
      if (tabInfo.host && cand.host && tabInfo.host === cand.host && hostFallback === null) {
        hostFallback = tid;
      }
    }
    if (siteFallback === null && tabInfo.site) {
      for (const cand of siteCandidates) {
        if (cand.site && tabInfo.site === cand.site) {
          siteFallback = tid;
          break;
        }
      }
    }
    return null;
  };
  for (const [tid, tabInfo] of agentTabUrls) {
    const exact = scanEntry(tid, tabInfo);
    if (exact !== null) return exact;
  }
  const now = Date.now();
  for (const [k, rec] of recentClosedAgentUrls) {
    if (!rec || now - rec.closedAt > RECENT_CLOSED_AGENT_URL_TTL_MS) {
      recentClosedAgentUrls.delete(k);
      continue;
    }
    const exact = scanEntry(rec.tabId, rec);
    if (exact !== null) return exact;
  }
  return hostFallback !== null ? hostFallback : siteFallback;
}

function isAgentDownloadItem(item) {
  if (!item || typeof item !== "object") return false;
  if (item.id !== undefined && activeAgentDownloadIds.has(item.id)) return true;
  if (findMatchingAgentTabId(item) !== null) return true;
  const hasActionWindow = inFlightAgentDownloadActions > 0 || Date.now() < downloadUiHoldUntil;
  if (hasActionWindow) {
    const rawUrl = String(item.url || "").trim().toLowerCase();
    const hasReferrer = Boolean(String(item.referrer || "").trim());
    if (!hasReferrer || rawUrl.startsWith("data:") || rawUrl.startsWith("blob:")) {
      return true;
    }
  }
  return false;
}

function safeSuggestedFilename(rawFilename) {
  const cleaned = String(rawFilename || "")
    .replace(/\\/g, "/")
    .split("/")
    .filter(seg => seg && seg !== "." && seg !== "..")
    .join("/");
  return cleaned || "download";
}

function arrayBufferToBase64(buf) {
  const bytes = new Uint8Array(buf);
  const chunks = [];
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + step)));
  }
  return btoa(chunks.join(""));
}

function decodeDataUrlToBase64(dataUrl) {
  const commaIdx = dataUrl.indexOf(",");
  if (commaIdx < 0) return null;
  const meta = dataUrl.slice(5, commaIdx);
  const body = dataUrl.slice(commaIdx + 1);
  if (/;base64$/i.test(meta)) {
    let normalized = body;
    if (normalized.includes("%")) {
      try {
        normalized = decodeURIComponent(normalized);
      } catch (_) {}
    }
    return normalized.replace(/\s+/g, "");
  }
  try {
    const decoded = decodeURIComponent(body);
    const bytes = new TextEncoder().encode(decoded);
    if (bytes.byteLength > AGENT_DOWNLOAD_STREAM_MAX_BYTES) return null;
    return arrayBufferToBase64(bytes.buffer);
  } catch (_) {
    return null;
  }
}

async function readUrlAsBase64FromTab(tabId, targetUrl, { allFrames = false, maxBytes = AGENT_DOWNLOAD_INLINE_MAX_BYTES } = {}) {
  if (!tabId || !targetUrl || !chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return null;
  }
  try {
    const target = allFrames ? { tabId, allFrames: true } : { tabId };
    const results = await chrome.scripting.executeScript({
      target,
      world: "MAIN",
      args: [targetUrl, maxBytes, AGENT_DOWNLOAD_STREAM_MAX_BYTES],
      func: async (u, inlineLimit, streamLimit) => {
        try {
          const resp = await fetch(u, { credentials: "include" });
          if (!resp.ok) return null;
          const lenHdr = Number(resp.headers && resp.headers.get ? resp.headers.get("content-length") : 0);
          if (lenHdr > streamLimit) return null;
          if (lenHdr > inlineLimit && !String(u || "").startsWith("blob:")) {
            return { tooLarge: true, size: lenHdr };
          }
          const blob = await resp.blob();
          if (blob.size > streamLimit) return null;
          if (blob.size > inlineLimit) {
            if (String(u || "").startsWith("blob:")) {
              window.__fmuBlobCache = window.__fmuBlobCache || new Map();
              window.__fmuBlobCache.set(u, blob);
            }
            return { tooLarge: true, size: blob.size, cached: String(u || "").startsWith("blob:") };
          }
          const dataUrl = await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onloadend = () => resolve(typeof reader.result === "string" ? reader.result : "");
            reader.onerror = () => resolve("");
            reader.readAsDataURL(blob);
          });
          const idx = dataUrl.indexOf(",");
          return idx >= 0 ? dataUrl.slice(idx + 1) : null;
        } catch (_) {
          return null;
        }
      }
    });
    if (Array.isArray(results)) {
      let tooLarge = null;
      for (const entry of results) {
        if (!entry) continue;
        if (typeof entry.result === "string") return entry.result;
        if (entry.result && typeof entry.result === "object" && entry.result.tooLarge && tooLarge === null) {
          tooLarge = { ...entry.result, frameId: entry.frameId };
        }
      }
      if (tooLarge !== null) return tooLarge;
    }
    return null;
  } catch (_) {
    return null;
  }
}

async function readBlobSliceAsBase64FromTab(tabId, blobUrl, start, end, frameId = undefined) {
  if (!tabId || !blobUrl || !chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return null;
  }
  try {
    const target = frameId !== undefined ? { tabId, frameIds: [frameId] } : { tabId, allFrames: true };
    const results = await chrome.scripting.executeScript({
      target,
      world: "MAIN",
      args: [blobUrl, start, end],
      func: async (u, s, e) => {
        try {
          let blob = window.__fmuBlobCache && window.__fmuBlobCache.get(u);
          if (!blob) {
            const resp = await fetch(u);
            if (!resp.ok) return null;
            blob = await resp.blob();
            window.__fmuBlobCache = window.__fmuBlobCache || new Map();
            window.__fmuBlobCache.set(u, blob);
          }
          const slice = blob.slice(s, e);
          const dataUrl = await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onloadend = () => resolve(typeof reader.result === "string" ? reader.result : "");
            reader.onerror = () => resolve("");
            reader.readAsDataURL(slice);
          });
          const idx = dataUrl.indexOf(",");
          return idx >= 0 ? dataUrl.slice(idx + 1) : null;
        } catch (_) {
          return null;
        }
      }
    });
    if (Array.isArray(results)) {
      for (const entry of results) {
        if (entry && typeof entry.result === "string") return entry.result;
      }
    }
    return null;
  } catch (_) {
    return null;
  }
}

async function releaseBlobFromTab(tabId, blobUrl, frameId = undefined) {
  if (!tabId || !blobUrl || !chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return;
  }
  try {
    const target = frameId !== undefined ? { tabId, frameIds: [frameId] } : { tabId, allFrames: true };
    await chrome.scripting.executeScript({
      target,
      world: "MAIN",
      args: [blobUrl],
      func: (u) => {
        try {
          if (typeof window.__fmuReleaseBlob === "function") {
            window.__fmuReleaseBlob(u);
          } else if (window.__fmuBlobCache) {
            window.__fmuBlobCache.delete(u);
          }
        } catch (_) {}
      }
    });
  } catch (_) {}
}

function sendBridgeDownloadMessage(type, payload, timeoutMs = 25000) {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    return Promise.resolve({ ok: false, error: "bridge not connected" });
  }
  const reqId = ++bridgeAckSeq;
  return new Promise((resolve) => {
    let settled = false;
    const done = (res) => {
      if (settled) return;
      settled = true;
      pendingBridgeAcks.delete(reqId);
      resolve(res);
    };
    const timer = setTimeout(() => done({ ok: false, error: "timeout" }), timeoutMs);
    pendingBridgeAcks.set(reqId, (ack) => {
      clearTimeout(timer);
      done(ack || { ok: false });
    });
    try {
      ws.send(JSON.stringify({ type, reqId, ...payload }));
    } catch (err) {
      clearTimeout(timer);
      done({ ok: false, error: String((err && err.message) || err) });
    }
  });
}

function sendSaveAgentDownloadToBridge(payload, timeoutMs = 25000) {
  return sendBridgeDownloadMessage("saveAgentDownload", payload, timeoutMs);
}

async function streamBase64ToBridge({ filename, url, tabId, dataBase64 }) {
  if (typeof dataBase64 !== "string") return false;
  const cleanB64 = /\s/.test(dataBase64) ? dataBase64.replace(/\s+/g, "") : dataBase64;
  const inlineCharLimit = Math.ceil((AGENT_DOWNLOAD_INLINE_MAX_BYTES * 4) / 3);
  if (cleanB64.length <= inlineCharLimit) {
    const ack = await sendSaveAgentDownloadToBridge({ filename, dataBase64: cleanB64, url, tabId });
    return Boolean(ack && ack.ok);
  }
  const startAck = await sendBridgeDownloadMessage("saveAgentDownloadStart", { filename, url, tabId });
  if (!startAck || !startAck.ok || !startAck.transferId) return false;
  const transferId = startAck.transferId;
  // Base64 chunk size must be a multiple of 4 characters
  const b64ChunkChars = 4 * 1024 * 1024;
  try {
    for (let off = 0; off < cleanB64.length; off += b64ChunkChars) {
      const chunk = cleanB64.slice(off, off + b64ChunkChars);
      const cAck = await sendBridgeDownloadMessage("saveAgentDownloadChunk", { transferId, dataBase64: chunk });
      if (!cAck || !cAck.ok) {
        await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
        return false;
      }
    }
    const endAck = await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: false });
    return Boolean(endAck && endAck.ok);
  } catch (_) {
    await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
    return false;
  }
}

async function streamBlobUrlFromTabToBridge(tabId, blobUrl, filename) {
  if (!blobUrl) return false;
  const candidates = [];
  if (tabId) candidates.push(Number(tabId));
  for (const candId of agentTabUrls.keys()) {
    if (!candidates.includes(Number(candId))) candidates.push(Number(candId));
  }
  for (const tid of candidates) {
    const res = await readUrlAsBase64FromTab(tid, blobUrl, { allFrames: true });
    if (typeof res === "string") {
      return await streamBase64ToBridge({ filename, url: blobUrl, tabId: tid, dataBase64: res });
    }
    if (res && typeof res === "object" && res.tooLarge && res.size > 0) {
      const startAck = await sendBridgeDownloadMessage("saveAgentDownloadStart", { filename, url: blobUrl, tabId: tid });
      if (!startAck || !startAck.ok || !startAck.transferId) {
        await releaseBlobFromTab(tid, blobUrl, res.frameId);
        return false;
      }
      const transferId = startAck.transferId;
      try {
        for (let off = 0; off < res.size; off += AGENT_DOWNLOAD_CHUNK_BYTES) {
          const end = Math.min(res.size, off + AGENT_DOWNLOAD_CHUNK_BYTES);
          const chunkB64 = await readBlobSliceAsBase64FromTab(tid, blobUrl, off, end, res.frameId);
          if (chunkB64 === null) {
            await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
            return false;
          }
          const cAck = await sendBridgeDownloadMessage("saveAgentDownloadChunk", { transferId, dataBase64: chunkB64 });
          if (!cAck || !cAck.ok) {
            await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
            return false;
          }
        }
        const endAck = await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: false });
        return Boolean(endAck && endAck.ok);
      } catch (_) {
        await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
        return false;
      } finally {
        await releaseBlobFromTab(tid, blobUrl, res.frameId);
      }
    }
  }
  return false;
}

async function streamWorkerFetchToBridge(rawUrl, filename, tabId) {
  if (typeof fetch !== "function") return false;
  let resp;
  try {
    resp = await fetch(rawUrl, { credentials: "include" });
  } catch (_) {
    return false;
  }
  if (!resp || !resp.ok) return false;
  const lenHdr = Number(resp.headers && resp.headers.get ? resp.headers.get("content-length") : 0);
  if (lenHdr > AGENT_DOWNLOAD_STREAM_MAX_BYTES) return false;
  if (resp.body && typeof resp.body.getReader === "function" && (!lenHdr || lenHdr > AGENT_DOWNLOAD_INLINE_MAX_BYTES)) {
    const startAck = await sendBridgeDownloadMessage("saveAgentDownloadStart", { filename, url: rawUrl, tabId });
    if (!startAck || !startAck.ok || !startAck.transferId) return false;
    const transferId = startAck.transferId;
    const reader = resp.body.getReader();
    let totalBytes = 0;
    let buffered = [];
    let bufferedLen = 0;
    const flushBuffer = async () => {
      if (bufferedLen === 0) return true;
      const merged = new Uint8Array(bufferedLen);
      let pos = 0;
      for (const part of buffered) {
        merged.set(part, pos);
        pos += part.byteLength;
      }
      buffered = [];
      bufferedLen = 0;
      const cAck = await sendBridgeDownloadMessage("saveAgentDownloadChunk", {
        transferId,
        dataBase64: arrayBufferToBase64(merged.buffer)
      });
      return Boolean(cAck && cAck.ok);
    };
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (value && value.byteLength > 0) {
          totalBytes += value.byteLength;
          if (totalBytes > AGENT_DOWNLOAD_STREAM_MAX_BYTES) {
            try { await reader.cancel(); } catch (_) {}
            await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
            return false;
          }
          buffered.push(value);
          bufferedLen += value.byteLength;
          if (bufferedLen >= AGENT_DOWNLOAD_CHUNK_BYTES) {
            if (!(await flushBuffer())) {
              try { await reader.cancel(); } catch (_) {}
              await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
              return false;
            }
          }
        }
      }
      if (!(await flushBuffer())) {
        await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
        return false;
      }
      const endAck = await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: false });
      return Boolean(endAck && endAck.ok);
    } catch (_) {
      try { await reader.cancel(); } catch (_) {}
      await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
      return false;
    }
  }
  try {
    const buf = await resp.arrayBuffer();
    if (buf.byteLength > AGENT_DOWNLOAD_STREAM_MAX_BYTES) return false;
    return await streamBase64ToBridge({
      filename,
      url: rawUrl,
      tabId,
      dataBase64: arrayBufferToBase64(buf)
    });
  } catch (_) {
    return false;
  }
}

function rejectAllPendingBridgeAcks(reason = "disconnected") {
  for (const [reqId, waiter] of Array.from(pendingBridgeAcks.entries())) {
    pendingBridgeAcks.delete(reqId);
    try { waiter({ ok: false, error: reason }); } catch (_) {}
  }
}

async function saveAgentDownloadViaBridge(item, filename) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  const rawUrl = String(item.finalUrl || item.url || "").trim();
  if (!rawUrl || isRecentPostUrl(rawUrl) || isRecentPostUrl(item.url)) return false;
  const tabId = findMatchingAgentTabId(item);
  let saved = false;
  if (rawUrl.startsWith("data:")) {
    const dataBase64 = decodeDataUrlToBase64(rawUrl);
    if (dataBase64 !== null) {
      saved = await streamBase64ToBridge({ filename, url: rawUrl, tabId, dataBase64 });
    }
  } else if (rawUrl.startsWith("blob:")) {
    saved = await streamBlobUrlFromTabToBridge(tabId, rawUrl, filename);
  } else if (/^https?:\/\//i.test(rawUrl)) {
    const tabInfo = tabId ? agentTabUrls.get(Number(tabId)) : null;
    const urlInfo = extractUrlOriginInfo(rawUrl);
    const sameOriginWithTab = Boolean(tabId && tabInfo && tabInfo.origin && urlInfo.origin && tabInfo.origin === urlInfo.origin);
    if (sameOriginWithTab) {
      const pageRes = await readUrlAsBase64FromTab(Number(tabId), rawUrl, { allFrames: false });
      if (typeof pageRes === "string") {
        saved = await streamBase64ToBridge({ filename, url: rawUrl, tabId, dataBase64: pageRes });
      }
    }
    if (!saved) {
      saved = await streamWorkerFetchToBridge(rawUrl, filename, tabId);
    }
    if (!saved && tabId && !sameOriginWithTab) {
      const pageRes = await readUrlAsBase64FromTab(Number(tabId), rawUrl, { allFrames: false });
      if (typeof pageRes === "string") {
        saved = await streamBase64ToBridge({ filename, url: rawUrl, tabId, dataBase64: pageRes });
      }
    }
  }
  if (!saved) return false;
  if (item.id !== undefined) {
    activeAgentDownloadIds.delete(item.id);
    if (chrome.downloads && typeof chrome.downloads.cancel === "function") {
      try { await chrome.downloads.cancel(item.id); } catch (_) {}
    }
    if (chrome.downloads && typeof chrome.downloads.erase === "function") {
      try { await chrome.downloads.erase({ id: item.id }); } catch (_) {}
    }
  }
  downloadUiHoldUntil = Math.max(downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
  scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
  return true;
}

function getHeaderValueCI(headers, name) {
  if (!Array.isArray(headers)) return "";
  const want = String(name || "").toLowerCase();
  for (const h of headers) {
    if (h && String(h.name || "").toLowerCase() === want) {
      return String(h.value || "");
    }
  }
  return "";
}

function parseContentDispositionFilename(cd) {
  const s = String(cd || "");
  if (!s) return "";
  const starMatch = s.match(/filename\*\s*=\s*(?:UTF-8''|utf-8''|[A-Za-z0-9_-]+''?)([^;\r\n]+)/i);
  if (starMatch && starMatch[1]) {
    try {
      return safeSuggestedFilename(decodeURIComponent(starMatch[1].trim().replace(/^["']|["']$/g, "")));
    } catch (_) {
      return safeSuggestedFilename(starMatch[1].trim().replace(/^["']|["']$/g, ""));
    }
  }
  const quotedMatch = s.match(/filename\s*=\s*"([^"\r\n]+)"/i);
  if (quotedMatch && quotedMatch[1]) {
    return safeSuggestedFilename(quotedMatch[1].trim());
  }
  const plainMatch = s.match(/filename\s*=\s*([^;\r\n]+)/i);
  if (plainMatch && plainMatch[1]) {
    return safeSuggestedFilename(plainMatch[1].trim().replace(/^['"]|['"]$/g, ""));
  }
  return "";
}

function inferFilenameFromUrlAndMime(rawUrl, mimeType) {
  try {
    const u = new URL(String(rawUrl || ""));
    const segs = u.pathname.split("/").filter(Boolean);
    if (segs.length > 0) {
      const last = decodeURIComponent(segs[segs.length - 1]);
      if (last && last.includes(".")) return safeSuggestedFilename(last);
    }
  } catch (_) {}
  const mime = String(mimeType || "").split(";")[0].trim().toLowerCase();
  const extMap = {
    "text/csv": ".csv",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/gzip": ".gz",
    "application/x-gzip": ".gz",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/json": ".json"
  };
  return `download${extMap[mime] || ""}`;
}

function isDownloadDocumentResponse(tabId, params) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return null;
  if (!params || typeof params !== "object") return null;
  const status = Number(params.responseStatusCode || 0);
  if (status < 200 || status >= 300) return null;
  const headers = params.responseHeaders;
  if (!Array.isArray(headers) || headers.length === 0) return null;
  const cd = getHeaderValueCI(headers, "content-disposition");
  const ct = getHeaderValueCI(headers, "content-type").split(";")[0].trim().toLowerCase();
  const isAttachment = /^\s*attachment\b/i.test(cd);
  const isInline = /^\s*inline\b/i.test(cd);
  const isDownloadMime = !isInline && (
    ct === "application/octet-stream"
    || ct === "application/force-download"
    || ct === "application/x-download"
    || ct === "application/zip"
    || ct === "application/gzip"
    || ct === "application/x-gzip"
    || ct === "application/x-tar"
    || ct === "text/csv"
    || ct === "application/vnd.ms-excel"
    || ct.startsWith("application/vnd.openxmlformats-officedocument.")
  );
  if (!isAttachment && !isDownloadMime) return null;
  // Do not hijack manual user downloads on unclaimed/unhydrated or idle user-opened tabs
  const claim = agentTabClaims.get(tabId);
  const hasActionWindow = inFlightAgentDownloadActions > 0 || Date.now() < downloadUiHoldUntil;
  if ((!claim || !claim.opened) && !hasActionWindow) return null;
  const reqUrl = String((params.request && params.request.url) || "");
  const method = String((params.request && params.request.method) || "GET").toUpperCase();
  const clRaw = getHeaderValueCI(headers, "content-length");
  const clNum = clRaw ? Number(clRaw) : 0;
  const contentLength = Number.isFinite(clNum) && clNum > 0 ? clNum : 0;
  const filename = parseContentDispositionFilename(cd) || inferFilenameFromUrlAndMime(reqUrl, ct);
  return { filename, url: reqUrl, contentLength, method };
}

function continuePausedFetchRequest(tabId, requestId) {
  if (!chrome.debugger || typeof chrome.debugger.sendCommand !== "function") return;
  chrome.debugger.sendCommand({ tabId }, "Fetch.continueResponse", { requestId }).catch(() => {
    chrome.debugger.sendCommand({ tabId }, "Fetch.continueRequest", { requestId }).catch(() => {});
  });
}

function handleFetchRequestPaused(tabId, params) {
  const requestId = params && params.requestId;
  if (!requestId) return;
  const match = isDownloadDocumentResponse(tabId, params);
  if (!match) {
    continuePausedFetchRequest(tabId, requestId);
    return;
  }
  // Avoid OOMing Chrome + Service Worker RAM by buffering >50MB responses as a single base64 string;
  // fall through so GET downloads stream via chrome.downloads -> streamWorkerFetchToBridge (ReadableStream).
  if (match.contentLength > AGENT_DOWNLOAD_MAX_BYTES) {
    continuePausedFetchRequest(tabId, requestId);
    return;
  }
  void (async () => {
    let saved = false;
    try {
      clearDownloadUiRestoreTimer();
      setDownloadUiEnabled(false);
      const bodyRes = await chrome.debugger.sendCommand({ tabId }, "Fetch.getResponseBody", { requestId });
      if (bodyRes && typeof bodyRes.body === "string") {
        let dataBase64;
        if (bodyRes.base64Encoded) {
          dataBase64 = bodyRes.body;
        } else {
          const bytes = new TextEncoder().encode(bodyRes.body);
          dataBase64 = arrayBufferToBase64(bytes.buffer);
        }
        saved = await streamBase64ToBridge({
          filename: match.filename,
          url: match.url,
          tabId,
          dataBase64
        });
      }
    } catch (_) {
      saved = false;
    }
    if (saved) {
      downloadUiHoldUntil = Math.max(downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
      scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
      try {
        await chrome.debugger.sendCommand({ tabId }, "Fetch.failRequest", {
          requestId,
          errorReason: "Aborted"
        });
      } catch (_) {
        continuePausedFetchRequest(tabId, requestId);
      }
    } else {
      scheduleDownloadUiRestore();
      continuePausedFetchRequest(tabId, requestId);
    }
  })();
}

async function enableFetchDownloadInterception(tabId) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  if (!attachedDebuggers.has(tabId) || fetchEnabledTabs.has(tabId)) return;
  if (!chrome.debugger || typeof chrome.debugger.sendCommand !== "function") return;
  try {
    await chrome.debugger.sendCommand({ tabId }, "Fetch.enable", {
      patterns: [{ requestStage: "Response", resourceType: "Document" }]
    });
    fetchEnabledTabs.add(tabId);
  } catch (_) {}
}

async function disableAllFetchInterception() {
  if (!chrome.debugger || typeof chrome.debugger.sendCommand !== "function") {
    fetchEnabledTabs.clear();
    return;
  }
  for (const tid of Array.from(fetchEnabledTabs)) {
    fetchEnabledTabs.delete(tid);
    try {
      await chrome.debugger.sendCommand({ tabId: tid }, "Fetch.disable", {});
    } catch (_) {}
  }
}

async function reconcileActiveAgentDownloads() {
  if (activeAgentDownloadIds.size > 0 && chrome.downloads && typeof chrome.downloads.search === "function") {
    try {
      const inProgress = (await chrome.downloads.search({ state: "in_progress" })) || [];
      const liveIds = new Set(inProgress.map(d => d && d.id).filter(id => id !== undefined));
      for (const id of Array.from(activeAgentDownloadIds)) {
        if (!liveIds.has(id)) {
          activeAgentDownloadIds.delete(id);
        }
      }
    } catch (_) {
      activeAgentDownloadIds.clear();
    }
  }
  restoreDownloadUiIfIdle();
}

function handleAgentDownloadDeterminingFilename(item, suggest) {
  if (item.id !== undefined) activeAgentDownloadIds.add(item.id);
  clearDownloadUiRestoreTimer();
  setDownloadUiEnabled(false);
  const filename = safeSuggestedFilename(item.filename);
  if (ws && ws.readyState === WebSocket.OPEN) {
    void (async () => {
      let savedByBridge = false;
      try {
        savedByBridge = await saveAgentDownloadViaBridge(item, filename);
      } catch (_) {}
      try {
        if (savedByBridge) {
          suggest();
        } else {
          suggest({ filename, conflictAction: "uniquify" });
        }
      } catch (_) {}
    })();
    return true;
  }
  suggest({ filename, conflictAction: "uniquify" });
  return false;
}

if (chrome.downloads) {
  if (chrome.downloads.onCreated && typeof chrome.downloads.onCreated.addListener === "function") {
    chrome.downloads.onCreated.addListener(item => {
      if (!isAgentDownloadItem(item)) return;
      if (item.id !== undefined) activeAgentDownloadIds.add(item.id);
      clearDownloadUiRestoreTimer();
      setDownloadUiEnabled(false);
    });
  }
  if (chrome.downloads.onDeterminingFilename && typeof chrome.downloads.onDeterminingFilename.addListener === "function") {
    chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
      if (typeof suggest !== "function") return;
      if (isAgentDownloadItem(item)) {
        return handleAgentDownloadDeterminingFilename(item, suggest);
      }
      if (!agentTabUrlsHydrated || (agentTabUrls.size === 0 && ws && ws.readyState === WebSocket.OPEN)) {
        void (async () => {
          await hydrateAgentTabUrlsFromClaims();
          if (isAgentDownloadItem(item)) {
            handleAgentDownloadDeterminingFilename(item, suggest);
          } else {
            try { suggest(); } catch (_) {}
          }
        })();
        return true;
      }
      suggest();
    });
  }
  if (chrome.downloads.onChanged && typeof chrome.downloads.onChanged.addListener === "function") {
    chrome.downloads.onChanged.addListener(delta => {
      if (!delta || delta.id === undefined || !activeAgentDownloadIds.has(delta.id)) return;
      const nextState = delta.state && delta.state.current;
      if (nextState === "complete" || nextState === "interrupted") {
        activeAgentDownloadIds.delete(delta.id);
        downloadUiHoldUntil = Math.max(downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
        scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
      }
    });
  }
}

function claimStorage() {
  return (chrome.storage && chrome.storage.session) || null;
}

function persistentStorage() {
  return (chrome.storage && (chrome.storage.local || chrome.storage.session)) || null;
}

function pushBridgeEvent(payload) {
  if (!ws || ws.readyState !== WebSocket.OPEN || !payload) return;
  try {
    ws.send(JSON.stringify(payload));
  } catch (_) {}
}

function markFmuGroupingTabs(tabIds, holdMs = 500) {
  const until = Date.now() + holdMs;
  for (const tid of Array.isArray(tabIds) ? tabIds : [tabIds]) {
    if (tid !== undefined && tid !== null) {
      fmuGroupingUntil.set(Number(tid), until);
    }
  }
}

function isFmuGroupingTab(tabId) {
  const until = fmuGroupingUntil.get(Number(tabId)) || 0;
  if (until > Date.now()) return true;
  if (until > 0) fmuGroupingUntil.delete(Number(tabId));
  return false;
}

function isTabInFlight(tabId) {
  const n = Number(tabId);
  return (
    (inFlightRpcCounts.get(n) || 0) > 0
    || n === activeScreencastTabId
    || capturingNetworkTabs.has(n)
    || cdpEventTabs.has(n)
    || navigatingTabIds.has(n)
    || closingTabIds.has(n)
  );
}

function normalizeClaimRecord(raw, now = Date.now()) {
  const base = raw && typeof raw === "object" ? raw : {};
  return {
    owner: String(base.owner || ""),
    opened: Boolean(base.opened),
    agent: String(base.agent || ""),
    createdAt: Number(base.createdAt) > 0 ? Number(base.createdAt) : now,
    lastUsedAt: Number(base.lastUsedAt) > 0 ? Number(base.lastUsedAt) : (Number(base.createdAt) > 0 ? Number(base.createdAt) : now),
    userTouched: Boolean(base.userTouched),
    keep: Boolean(base.keep),
    keepReason: String(base.keepReason || ""),
    ephemeral: Boolean(base.ephemeral),
    parkedAt: Number(base.parkedAt) > 0 ? Number(base.parkedAt) : 0
  };
}

function loadAgentTabClaims() {
  if (!agentTabClaimsLoaded) {
    const cStore = claimStorage();
    const pStore = persistentStorage();
    agentTabClaimsLoaded = Promise.all([
      cStore ? cStore.get(AGENT_TAB_CLAIMS_KEY).catch(() => ({})) : Promise.resolve({}),
      pStore ? pStore.get(AGENT_GROUP_TITLES_KEY).catch(() => ({})) : Promise.resolve({})
    ]).then(([savedClaims, savedGroups]) => {
      const now = Date.now();
      for (const [tabId, claim] of Object.entries((savedClaims && savedClaims[AGENT_TAB_CLAIMS_KEY]) || {})) {
        agentTabClaims.set(Number(tabId), normalizeClaimRecord(claim, now));
      }
      const rawTitles = savedGroups && savedGroups[AGENT_GROUP_TITLES_KEY];
      if (Array.isArray(rawTitles)) {
        for (const title of rawTitles) {
          const clean = String(title || "").trim();
          if (clean) agentGroupTitles.add(clean);
        }
      }
    });
  }
  return agentTabClaimsLoaded;
}

function saveAgentTabClaims() {
  const store = claimStorage();
  return store ? store.set({ [AGENT_TAB_CLAIMS_KEY]: Object.fromEntries(agentTabClaims) }) : Promise.resolve();
}

function saveAgentGroupTitles() {
  const store = persistentStorage();
  return store ? store.set({ [AGENT_GROUP_TITLES_KEY]: Array.from(agentGroupTitles) }) : Promise.resolve();
}

function isAgentGroupTitle(rawTitle) {
  const title = String(rawTitle || "").trim();
  if (!title) return false;
  return AGENT_GROUP_TITLE_RE.test(title) || agentGroupTitles.has(title);
}

async function rememberAgentGroupTitle(rawTitle) {
  const title = String(rawTitle || "").trim();
  if (!title || AGENT_GROUP_TITLE_RE.test(title)) return;
  await loadAgentTabClaims();
  if (agentGroupTitles.has(title)) return;
  agentGroupTitles.add(title);
  while (agentGroupTitles.size > 256) {
    const oldest = agentGroupTitles.values().next().value;
    if (oldest === undefined) break;
    agentGroupTitles.delete(oldest);
  }
  await saveAgentGroupTitles();
}

async function isAgentGroupId(groupId) {
  if (groupId === undefined || groupId === null || groupId < 0) return false;
  if (!chrome.tabGroups || typeof chrome.tabGroups.get !== "function") return false;
  try {
    await loadAgentTabClaims();
    const g = await chrome.tabGroups.get(groupId);
    return Boolean(g && isAgentGroupTitle(g.title));
  } catch (_) {
    return false;
  }
}

async function claimTab(tabId, owner, opened, agent = "", meta = null) {
  await loadAgentTabClaims();
  const now = Date.now();
  const prev = agentTabClaims.get(tabId);
  const m = meta && typeof meta === "object" ? meta : {};
  const nextKeep = m.keep !== undefined ? Boolean(m.keep) : Boolean(prev && prev.keep);
  const nextKeepReason = m.keepReason !== undefined
    ? String(m.keepReason || "")
    : (nextKeep ? String((prev && prev.keepReason) || "") : "");
  const nextEphemeral = m.ephemeral !== undefined ? Boolean(m.ephemeral) : Boolean(prev && prev.ephemeral);
  const nextUserTouched = m.userTouched !== undefined
    ? Boolean(m.userTouched)
    : Boolean((prev && prev.userTouched) || recentlyActivatedTabIds.has(Number(tabId)));
  agentTabClaims.set(tabId, {
    owner: owner || (prev ? prev.owner : ""),
    opened: Boolean(opened || (prev && prev.opened)),
    agent: agent || (prev && prev.agent) || "",
    createdAt: (prev && Number(prev.createdAt) > 0) ? Number(prev.createdAt) : now,
    lastUsedAt: now,
    userTouched: nextUserTouched,
    keep: nextKeep,
    keepReason: nextKeepReason,
    ephemeral: nextEphemeral,
    parkedAt: 0
  });
  lastClaimTouchSavedAt.set(Number(tabId), now);
  await saveAgentTabClaims();
}

function touchAgentTab(tabId, now = Date.now()) {
  if (tabId === undefined || tabId === null) return;
  const tid = Number(tabId);
  const claim = agentTabClaims.get(tid);
  if (!claim) return;
  claim.lastUsedAt = now;
  claim.parkedAt = 0;
  const lastSaved = lastClaimTouchSavedAt.get(tid) || 0;
  if (now - lastSaved >= CLAIM_TOUCH_SAVE_INTERVAL_MS) {
    lastClaimTouchSavedAt.set(tid, now);
    void saveAgentTabClaims();
  }
}

async function bindSessionTab(sessionId, tabId, owner, prevGroupId = undefined, agent = "", meta = null) {
  sessionTabs.set(sessionId, tabId);
  await loadAgentTabClaims();
  const prev = agentTabClaims.get(tabId);
  const inheritedOpened = !prev && (await isAgentGroupId(prevGroupId));
  await claimTab(tabId, owner, inheritedOpened, agent, meta);
}

async function foreignTabIds(owner) {
  if (!owner) return new Set();
  await loadAgentTabClaims();
  return new Set([...agentTabClaims].filter(([, c]) => c.owner && c.owner !== owner).map(([tabId]) => tabId));
}

async function releaseTabClaims(tabIds) {
  await loadAgentTabClaims();
  let changed = false;
  for (const tabId of tabIds) {
    agentTabUrls.delete(Number(tabId));
    lastClaimTouchSavedAt.delete(Number(tabId));
    changed = agentTabClaims.delete(tabId) || changed;
  }
  if (changed) await saveAgentTabClaims();
}

function mergeCleanupPolicy(override = null) {
  const src = override && typeof override === "object" ? override : {};
  const modeRaw = String(src.mode || lastCleanupPolicy.mode || DEFAULT_CLEANUP_POLICY.mode).toLowerCase();
  const mode = (modeRaw === "off" || modeRaw === "park" || modeRaw === "safe-reap") ? modeRaw : DEFAULT_CLEANUP_POLICY.mode;
  const num = (key) => {
    const v = src[key] !== undefined ? Number(src[key]) : Number(lastCleanupPolicy[key]);
    return Number.isFinite(v) && v >= 0 ? v : DEFAULT_CLEANUP_POLICY[key];
  };
  return {
    mode,
    blankIdleSec: num("blankIdleSec"),
    parkIdleSec: num("parkIdleSec"),
    reapIdleSec: num("reapIdleSec"),
    handoffCollapseIdleSec: num("handoffCollapseIdleSec"),
    maxIdleAgentTabs: Math.floor(num("maxIdleAgentTabs"))
  };
}

function hasActiveDownloadForTab(tabId) {
  if (activeAgentDownloadIds.size === 0) return false;
  const n = Number(tabId);
  const tabInfo = agentTabUrls.get(n);
  return Boolean(tabInfo && inFlightAgentDownloadActions > 0);
}

function isProtectedPageUrlOrTitle(rawUrl, rawTitle) {
  const url = String(rawUrl || "").trim();
  const title = String(rawTitle || "").trim();
  if (PROTECTED_AUTH_URL_RE.test(url)) return "auth-or-payment-url";
  if (PROTECTED_AUTH_TITLE_RE.test(title)) return "auth-or-payment-title";
  try {
    const parsed = new URL(url);
    const host = (parsed.hostname || "").toLowerCase();
    const path = String(parsed.pathname || "").toLowerCase();
    if (PROTECTED_WORK_HOST_RE.test(host)) return "stateful-workspace";
    if (host.endsWith("kaggle.com") && PROTECTED_WORK_PATH_RE.test(path)) return "stateful-workspace";
    if (PROTECTED_WORK_PATH_RE.test(path)) return "stateful-workspace";
  } catch (_) {}
  return "";
}

function classifyAgentTab(tab, claim, groupTitle, now, ownerActivityMap = lastOwnerActivityMs) {
  const url = String((tab && (tab.url || tab.pendingUrl)) || "");
  const title = String((tab && tab.title) || "");
  if (!claim || !claim.opened) {
    return { bucket: "user", reason: "user-opened", idleSec: 0, ownerIdleSec: null };
  }
  const lastUsedAt = Number(claim.lastUsedAt || claim.createdAt || now);
  const idleSec = Math.max(0, Math.floor((now - lastUsedAt) / 1000));
  let ownerIdleSec = null;
  if (claim.owner && ownerActivityMap && ownerActivityMap.has(claim.owner)) {
    ownerIdleSec = Math.max(0, Math.floor((now - Number(ownerActivityMap.get(claim.owner) || now)) / 1000));
  }
  if (tab.active) return { bucket: "C", reason: "active-tab", idleSec, ownerIdleSec };
  if (tab.pinned) return { bucket: "C", reason: "pinned", idleSec, ownerIdleSec };
  if (tab.audible) return { bucket: "C", reason: "audible", idleSec, ownerIdleSec };
  if (claim.userTouched) return { bucket: "C", reason: "user-touched", idleSec, ownerIdleSec };
  if (claim.keep) {
    return {
      bucket: "C",
      reason: claim.keepReason ? `keep:${claim.keepReason}` : "keep",
      idleSec,
      ownerIdleSec
    };
  }
  if (isTabInFlight(tab.id)) return { bucket: "C", reason: "in-flight", idleSec, ownerIdleSec };
  if (hasActiveDownloadForTab(tab.id)) return { bucket: "C", reason: "active-download", idleSec, ownerIdleSec };
  if (BLANK_OR_ERROR_URL_RE.test(url)) return { bucket: "A", reason: "blank-or-error", idleSec, ownerIdleSec };
  const protectedReason = isProtectedPageUrlOrTitle(url, title);
  if (protectedReason) return { bucket: "C", reason: protectedReason, idleSec, ownerIdleSec };
  if (claim.ephemeral) return { bucket: "A", reason: "ephemeral", idleSec, ownerIdleSec };
  return { bucket: "B", reason: "idle-agent-tab", idleSec, ownerIdleSec };
}

async function checkTabDomSafeToClose(tabId, tabObj) {
  if (!tabObj) return { safe: false, reason: "missing-tab" };
  if (isDiscardedTab(tabObj)) return { safe: true, reason: "discarded" };
  const url = String(tabObj.url || tabObj.pendingUrl || "");
  if (BLANK_OR_ERROR_URL_RE.test(url)) return { safe: true, reason: "blank-or-error" };
  if (!isDebuggableTabUrl(url)) return { safe: false, reason: "non-web-url" };
  if (!chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return { safe: true, reason: "no-scripting-api" };
  }
  try {
    const results = await withTimeout(
      chrome.scripting.executeScript({
        target: { tabId },
        world: "MAIN",
        func: () => {
          try {
            if (typeof window.onbeforeunload === "function") {
              return { safe: false, reason: "beforeunload" };
            }
            const media = document.querySelectorAll("video, audio");
            for (const m of media) {
              if (!m.paused && !m.ended && m.readyState >= 2) {
                return { safe: false, reason: "playing-media" };
              }
            }
            const isSearchLike = (el) => {
              const type = String(el.type || "").toLowerCase();
              const role = String(el.getAttribute("role") || "").toLowerCase();
              const name = String(el.name || el.id || el.getAttribute("aria-label") || el.placeholder || "").toLowerCase();
              return type === "search" || role === "searchbox" || /^(?:q|query|search|s|keyword|filter)$/.test(name) || name.includes("search");
            };
            const isVisible = (el) => {
              const r = el.getBoundingClientRect();
              return Boolean(r && r.width > 0 && r.height > 0);
            };
            for (const ta of document.querySelectorAll("textarea")) {
              if (!isVisible(ta) || ta.readOnly || ta.disabled) continue;
              const val = String(ta.value || "").trim();
              const def = String(ta.defaultValue || "").trim();
              if (val && val !== def && !isSearchLike(ta)) {
                return { safe: false, reason: "dirty-textarea" };
              }
            }
            for (const inp of document.querySelectorAll("input")) {
              if (!isVisible(inp) || inp.readOnly || inp.disabled) continue;
              const type = String(inp.type || "text").toLowerCase();
              if (!["text", "email", "tel", "password", "url", "number", "date"].includes(type)) continue;
              if (isSearchLike(inp)) continue;
              const val = String(inp.value || "").trim();
              const def = String(inp.defaultValue || "").trim();
              if (val && val !== def) {
                return { safe: false, reason: "dirty-input" };
              }
            }
            for (const ce of document.querySelectorAll('[contenteditable="true"], [contenteditable=""], [contenteditable="plaintext-only"]')) {
              if (!isVisible(ce)) continue;
              const txt = String(ce.innerText || ce.textContent || "").trim();
              if (txt.length >= 2 && !isSearchLike(ce)) {
                return { safe: false, reason: "dirty-contenteditable" };
              }
            }
            return { safe: true, reason: "clean" };
          } catch (_) {
            return { safe: false, reason: "probe-error" };
          }
        }
      }),
      800,
      "dom safety check timed out"
    );
    const first = Array.isArray(results) && results[0] ? results[0].result : null;
    if (first && typeof first === "object" && typeof first.safe === "boolean") {
      return first;
    }
    return { safe: false, reason: "probe-empty" };
  } catch (_) {
    return { safe: false, reason: "probe-failed" };
  }
}

async function checkTabHasPlayingMedia(tabId, tabObj) {
  if (!tabObj || isDiscardedTab(tabObj)) return false;
  const url = String(tabObj.url || tabObj.pendingUrl || "");
  if (BLANK_OR_ERROR_URL_RE.test(url) || !isDebuggableTabUrl(url)) return false;
  if (!chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return false;
  }
  try {
    const results = await withTimeout(
      chrome.scripting.executeScript({
        target: { tabId },
        world: "MAIN",
        func: () => {
          try {
            for (const m of document.querySelectorAll("video, audio")) {
              if (!m.paused && !m.ended && m.readyState >= 2) {
                return true;
              }
            }
            return false;
          } catch (_) {
            return false;
          }
        }
      }),
      400,
      "playing media check timed out"
    );
    return Boolean(Array.isArray(results) && results[0] && results[0].result === true);
  } catch (_) {
    return false;
  }
}

async function getProtectedCloseReason(tabId, tabObj, claim) {
  if (tabObj) {
    if (tabObj.active) return "active-tab";
    if (tabObj.pinned) return "pinned";
    if (tabObj.audible) return "audible";
  }
  if (claim) {
    if (claim.userTouched) return "user-touched";
    if (claim.keep) return claim.keepReason ? `keep:${claim.keepReason}` : "keep";
  }
  if (tabObj && (await checkTabHasPlayingMedia(tabId, tabObj))) {
    return "playing-media";
  }
  return "";
}

async function sweepAgentTabsImpl(opts = {}) {
  await loadAgentTabClaims();
  if (opts.policy && typeof opts.policy === "object") {
    lastCleanupPolicy = mergeCleanupPolicy(opts.policy);
  }
  if (opts.ownerActivity && typeof opts.ownerActivity === "object") {
    lastOwnerActivityMs = new Map(
      Object.entries(opts.ownerActivity).map(([k, v]) => [String(k), Number(v) || 0])
    );
  }
  const policy = mergeCleanupPolicy(opts.mode ? { ...opts.policy, mode: opts.mode } : opts.policy);
  const dryRun = Boolean(opts.dryRun);
  const forceSafeReap = Boolean(opts.forceSafeReap);
  const now = Number(opts.nowMs) > 0 ? Number(opts.nowMs) : Date.now();
  const allTabs = (chrome.tabs && typeof chrome.tabs.query === "function")
    ? (await chrome.tabs.query({})) || []
    : [];
  const liveIds = new Set(allTabs.filter(t => t && t.id !== undefined).map(t => t.id));
  const groupById = new Map();
  if (chrome.tabGroups && typeof chrome.tabGroups.query === "function") {
    try {
      const groups = (await chrome.tabGroups.query({})) || [];
      for (const g of groups) {
        if (g && g.id !== undefined) groupById.set(g.id, g);
      }
    } catch (_) {}
  }

  let claimsDirty = false;
  for (const tid of Array.from(agentTabClaims.keys())) {
    if (!liveIds.has(tid)) {
      agentTabClaims.delete(tid);
      lastClaimTouchSavedAt.delete(tid);
      claimsDirty = true;
    }
  }
  // Adopt unclaimed tabs sitting inside Agent tab groups with a full grace period (lastUsedAt = now)
  for (const t of allTabs) {
    if (!t || t.id === undefined || agentTabClaims.has(t.id)) continue;
    const g = (t.groupId !== undefined && t.groupId >= 0) ? groupById.get(t.groupId) : null;
    if (g && isAgentGroupTitle(g.title)) {
      agentTabClaims.set(t.id, normalizeClaimRecord({ owner: "", opened: true, createdAt: now, lastUsedAt: now }, now));
      claimsDirty = true;
    }
  }
  if (claimsDirty && !dryRun) {
    await saveAgentTabClaims();
  }

  const entries = [];
  const counts = { total: allTabs.length, user: 0, active: 0, bucketA: 0, bucketB: 0, bucketC: 0, parked: 0, reaped: 0, collapsed: 0 };
  const ownerGuardSec = Math.min(policy.reapIdleSec, 900);

  for (const t of allTabs) {
    if (!t || t.id === undefined) continue;
    const g = (t.groupId !== undefined && t.groupId >= 0) ? groupById.get(t.groupId) : null;
    const gTitle = g ? String(g.title || "") : "";
    const claim = agentTabClaims.get(t.id) || null;
    const cls = classifyAgentTab(t, claim, gTitle, now, lastOwnerActivityMs);
    if (cls.bucket === "user") counts.user += 1;
    else if (cls.bucket === "A") counts.bucketA += 1;
    else if (cls.bucket === "B") counts.bucketB += 1;
    else if (cls.bucket === "C") counts.bucketC += 1;
    if (cls.bucket !== "user" && cls.idleSec < policy.parkIdleSec) counts.active += 1;
    entries.push({
      tab: t,
      claim,
      group: g,
      groupTitle: gTitle,
      bucket: cls.bucket,
      reason: cls.reason,
      idleSec: cls.idleSec,
      ownerIdleSec: cls.ownerIdleSec,
      discarded: isDiscardedTab(t),
      action: "keep"
    });
  }

  const effectiveMode = forceSafeReap ? "safe-reap" : policy.mode;
  const reapedTabs = [];
  const parkedTabIds = [];
  const collapsedGroupIds = [];
  const reapedIdSet = new Set();

  if (effectiveMode !== "off") {
    const canReap = effectiveMode === "safe-reap";
    const reapCandidates = [];
    const idleBucketB = [];

    for (const item of entries) {
      if (item.bucket === "A") {
        const due = forceSafeReap || item.idleSec >= policy.blankIdleSec;
        if (canReap && due) {
          reapCandidates.push({ item, reapReason: item.reason });
        }
      } else if (item.bucket === "B") {
        const ownerIdleOk = !item.claim.owner || item.ownerIdleSec === null || item.ownerIdleSec >= ownerGuardSec;
        const ttlDue = item.idleSec >= policy.reapIdleSec && ownerIdleOk;
        const manualDue = forceSafeReap && item.idleSec >= Math.min(60, policy.parkIdleSec);
        if (canReap && (ttlDue || manualDue)) {
          reapCandidates.push({ item, reapReason: manualDue && !ttlDue ? "manual-safe-sweep" : "idle-ttl" });
        } else if (item.idleSec >= policy.parkIdleSec) {
          idleBucketB.push(item);
        }
      }
    }

    // Soft-cap LRU overflow eviction for idle Bucket B tabs (oldest first)
    if (canReap && policy.maxIdleAgentTabs > 0 && idleBucketB.length > policy.maxIdleAgentTabs) {
      const sortedIdleB = idleBucketB.slice().sort((a, b) => b.idleSec - a.idleSec);
      const excess = sortedIdleB.length - policy.maxIdleAgentTabs;
      for (let i = 0; i < excess; i++) {
        reapCandidates.push({ item: sortedIdleB[i], reapReason: "idle-cap-lru" });
      }
    }

    const plannedReapIds = new Set(reapCandidates.map(c => c.item.tab.id));

    // Reap stage (Bucket A + eligible Bucket B after final live & DOM safety verification)
    for (const cand of reapCandidates) {
      const { item, reapReason } = cand;
      const tid = item.tab.id;
      let liveTab = item.tab;
      if (chrome.tabs && typeof chrome.tabs.get === "function") {
        try {
          liveTab = await chrome.tabs.get(tid);
        } catch (_) {
          continue;
        }
      }
      const freshClaim = agentTabClaims.get(tid);
      if (!freshClaim || !freshClaim.opened || freshClaim.userTouched || freshClaim.keep || isTabInFlight(tid)) {
        item.bucket = "C";
        item.reason = "recheck-protected";
        plannedReapIds.delete(tid);
        continue;
      }
      if (liveTab.active || liveTab.pinned || liveTab.audible) {
        item.bucket = "C";
        item.reason = liveTab.active ? "active-tab" : (liveTab.pinned ? "pinned" : "audible");
        plannedReapIds.delete(tid);
        continue;
      }
      if (item.bucket === "B") {
        const domCheck = await checkTabDomSafeToClose(tid, liveTab);
        if (!domCheck.safe) {
          item.bucket = "C";
          item.reason = domCheck.reason;
          counts.bucketB = Math.max(0, counts.bucketB - 1);
          counts.bucketC += 1;
          plannedReapIds.delete(tid);
          continue;
        }
      }
      item.action = dryRun ? "would-reap" : "reaped";
      if (!dryRun) {
        const closed = await closeChromeTabIgnoringBeforeUnload(tid, liveTab);
        if (closed) {
          reapedIdSet.add(tid);
          attachedDebuggers.delete(tid);
          debuggerLastUsedAt.delete(tid);
          verifiedRendererTabs.delete(tid);
          initializedRuntimeTabs.delete(tid);
          await releaseTabClaims([tid]);
          for (const [sid, mappedTid] of Array.from(sessionTabs.entries())) {
            if (mappedTid === tid) sessionTabs.delete(sid);
          }
          const rec = {
            tabId: tid,
            url: String(liveTab.url || liveTab.pendingUrl || ""),
            title: String(liveTab.title || ""),
            groupTitle: item.groupTitle,
            bucket: item.bucket,
            reason: reapReason,
            closedAt: now
          };
          reapedTabs.push(rec);
          counts.reaped += 1;
        }
      } else {
        reapedTabs.push({
          tabId: tid,
          url: String(liveTab.url || liveTab.pendingUrl || ""),
          title: String(liveTab.title || ""),
          groupTitle: item.groupTitle,
          bucket: item.bucket,
          reason: reapReason,
          closedAt: now
        });
        counts.reaped += 1;
      }
    }

    // Park stage: discard idle Bucket B tabs that were not reaped
    for (const item of entries) {
      const tid = item.tab.id;
      if (item.bucket !== "B" || plannedReapIds.has(tid) || reapedIdSet.has(tid)) continue;
      if (item.idleSec < policy.parkIdleSec || item.discarded) continue;
      const domCheck = await checkTabDomSafeToClose(tid, item.tab);
      if (!domCheck.safe) {
        item.bucket = "C";
        item.reason = domCheck.reason;
        counts.bucketB = Math.max(0, counts.bucketB - 1);
        counts.bucketC += 1;
        continue;
      }
      item.action = dryRun ? "would-park" : "parked";
      if (!dryRun) {
        if (attachedDebuggers.has(tid) && chrome.debugger && typeof chrome.debugger.detach === "function") {
          attachedDebuggers.delete(tid);
          debuggerLastUsedAt.delete(tid);
          verifiedRendererTabs.delete(tid);
          try { await chrome.debugger.detach({ tabId: tid }); } catch (_) {}
        }
        if (chrome.tabs && typeof chrome.tabs.discard === "function") {
          try {
            await chrome.tabs.discard(tid);
            item.discarded = true;
            if (item.claim) {
              item.claim.parkedAt = now;
              claimsDirty = true;
            }
            parkedTabIds.push(tid);
            counts.parked += 1;
          } catch (_) {}
        }
      } else {
        parkedTabIds.push(tid);
        counts.parked += 1;
      }
    }

    // Group collapse stage: collapse Agent tab groups whose remaining tabs are all idle and non-active
    if (chrome.tabGroups && typeof chrome.tabGroups.update === "function") {
      const byGroup = new Map();
      for (const item of entries) {
        if (reapedIdSet.has(item.tab.id)) continue;
        const gid = item.tab.groupId;
        if (gid === undefined || gid === null || gid < 0) continue;
        if (!byGroup.has(gid)) byGroup.set(gid, []);
        byGroup.get(gid).push(item);
      }
      for (const [gid, members] of byGroup.entries()) {
        const g = groupById.get(gid);
        if (!g || g.collapsed) continue;
        const title = String(g.title || "").trim();
        const isAgentGroup = isAgentGroupTitle(title) || members.every(m => m.claim && m.claim.opened);
        if (!isAgentGroup) continue;
        if (members.some(m => m.tab.active || m.tab.audible || isTabInFlight(m.tab.id))) continue;
        const allIdleForCollapse = members.every(m => {
          if (m.bucket === "user") return false;
          const threshold = m.bucket === "C" ? policy.handoffCollapseIdleSec : policy.parkIdleSec;
          return m.idleSec >= threshold;
        });
        if (!allIdleForCollapse) continue;
        if (!dryRun) {
          try {
            await chrome.tabGroups.update(gid, { collapsed: true });
            collapsedGroupIds.push(gid);
            counts.collapsed += 1;
          } catch (_) {}
        } else {
          collapsedGroupIds.push(gid);
          counts.collapsed += 1;
        }
      }
    }

    if (claimsDirty && !dryRun) {
      await saveAgentTabClaims();
    }
    if (!dryRun && reapedTabs.length > 0) {
      pushBridgeEvent({ type: "tabsReaped", tabs: reapedTabs });
    }
  }

  return {
    mode: effectiveMode,
    dryRun,
    policy,
    counts,
    parkedTabIds,
    collapsedGroupIds,
    reapedTabs,
    tabs: entries.map(item => ({
      tabId: item.tab.id,
      windowId: item.tab.windowId,
      groupId: item.tab.groupId !== undefined ? item.tab.groupId : -1,
      groupTitle: item.groupTitle,
      active: Boolean(item.tab.active),
      pinned: Boolean(item.tab.pinned),
      audible: Boolean(item.tab.audible),
      discarded: Boolean(item.discarded),
      url: String(item.tab.url || item.tab.pendingUrl || ""),
      title: String(item.tab.title || ""),
      bucket: item.bucket,
      reason: item.reason,
      idleSec: item.idleSec,
      ownerIdleSec: item.ownerIdleSec,
      opened: Boolean(item.claim && item.claim.opened),
      userTouched: Boolean(item.claim && item.claim.userTouched),
      keep: Boolean(item.claim && item.claim.keep),
      keepReason: String((item.claim && item.claim.keepReason) || ""),
      ephemeral: Boolean(item.claim && item.claim.ephemeral),
      action: item.action
    }))
  };
}

async function sweepAgentTabs(opts = {}) {
  if (activeSweepPromise) {
    try { await activeSweepPromise; } catch (_) {}
  }
  const run = sweepAgentTabsImpl(opts);
  activeSweepPromise = run;
  try {
    return await run;
  } finally {
    if (activeSweepPromise === run) activeSweepPromise = null;
  }
}

async function findRecyclableBlankTab(owner, sessionName, targetWindowId = undefined) {
  await loadAgentTabClaims();
  if (!chrome.tabs || typeof chrome.tabs.query !== "function") return null;
  const allTabs = (await chrome.tabs.query({})) || [];
  let targetGroupId = undefined;
  if (sessionName) {
    const found = await findGroupWindowId(sessionName, targetWindowId);
    targetGroupId = found.groupId;
  }
  const candidates = [];
  for (const t of allTabs) {
    if (!t || t.id === undefined) continue;
    if (t.active || t.pinned || t.audible || isDiscardedTab(t) || isTabInFlight(t.id)) continue;
    const claim = agentTabClaims.get(t.id);
    if (!claim || !claim.opened || claim.userTouched || claim.keep) continue;
    if (owner) {
      if (claim.owner && claim.owner !== owner) continue;
      if (!claim.owner && (targetGroupId === undefined || t.groupId !== targetGroupId)) continue;
    } else if (targetGroupId !== undefined && t.groupId !== targetGroupId) {
      continue;
    }
    const u = String(t.url || t.pendingUrl || "");
    if (!BLANK_OR_ERROR_URL_RE.test(u)) continue;
    if (targetWindowId !== undefined && t.windowId !== targetWindowId) continue;
    candidates.push({ tab: t, sameGroup: targetGroupId !== undefined && t.groupId === targetGroupId });
  }
  candidates.sort((a, b) => Number(b.sameGroup) - Number(a.sameGroup));
  return candidates.length > 0 ? candidates[0].tab : null;
}

function loadStrictCspHosts() {
  if (!strictCspHostsLoaded) {
    const store = persistentStorage();
    strictCspHostsLoaded = store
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
  return strictCspHostsLoaded;
}

async function rememberStrictCspHost(host) {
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
  fmuGroupingUntil.delete(Number(tabId));
  recentlyActivatedTabIds.delete(Number(tabId));
  fmuRestoringTabIds.delete(Number(tabId));
  fmuSuppressTouchUntil.delete(Number(tabId));
  fileChooserInterceptSeq.delete(Number(tabId));
  clearTabNavGeneration(tabId);
  for (const [sid, tid] of Array.from(sessionTabs.entries())) {
    if (tid === tabId) sessionTabs.delete(sid);
  }
  const netPrefix = `${tabId}:`;
  for (const key of Array.from(pendingNetRequests.keys())) {
    if (key.startsWith(netPrefix)) pendingNetRequests.delete(key);
  }
  if (activeScreencastTabId === tabId || desiredScreencastTabId === tabId) {
    void stopLiveScreencast(tabId);
  }
  clearPendingPreview(tabId);
  pushBridgeEvent({ type: "tabRemoved", tabId });
  return releaseTabClaims([tabId]);
});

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
    recentlyActivatedTabIds.add(tid);
    if (recentlyActivatedTabIds.size > 512) {
      const oldest = recentlyActivatedTabIds.values().next().value;
      if (oldest !== undefined) recentlyActivatedTabIds.delete(oldest);
    }
    void (async () => {
      await loadAgentTabClaims();
      const claim = agentTabClaims.get(tid);
      if (claim && claim.opened && !claim.userTouched) {
        claim.userTouched = true;
        claim.parkedAt = 0;
        await saveAgentTabClaims();
        pushBridgeEvent({ type: "tabUserTouched", tabId: tid, reason: "activated" });
      }
    })();
  });
}

if (chrome.tabs && chrome.tabs.onCreated && typeof chrome.tabs.onCreated.addListener === "function") {
  chrome.tabs.onCreated.addListener(tab => {
    if (!tab || tab.id === undefined) return;
    removedTabIds.delete(tab.id);
    const createdActive = Boolean(tab.active || recentlyActivatedTabIds.has(Number(tab.id)));
    const createdUrl = String(tab.pendingUrl || tab.url || "");
    const openerInFlight = tab.openerTabId !== undefined && isTabInFlight(tab.openerTabId);
    if (openerInFlight) {
      fmuSuppressTouchUntil.set(Number(tab.id), Date.now() + 1500);
    }
    void (async () => {
      await loadAgentTabClaims();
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
      if (openerClaim && openerClaim.opened) {
        inheritedOwner = openerClaim.owner || "";
        inheritedAgent = openerClaim.agent || "";
        shouldClaim = true;
      } else if (inAgentGroup) {
        inheritedOwner = (openerClaim && openerClaim.owner) || "";
        inheritedAgent = (openerClaim && openerClaim.agent) || "";
        shouldClaim = true;
      } else if (!openerClaim && openerTab && (await isAgentGroupId(openerTab.groupId))) {
        shouldClaim = true;
      }
      if (shouldClaim && !removedTabIds.has(tab.id)) {
        const userForeground = createdActive || recentlyActivatedTabIds.has(Number(tab.id));
        if (userForeground && !openerInFlight) {
          if (inAgentGroup) {
            await claimTab(tab.id, "", false, "", { userTouched: true });
          }
          return;
        }
        if (createdUrl) rememberAgentTabUrl(tab.id, createdUrl);
        await claimTab(
          tab.id,
          inheritedOwner,
          true,
          inheritedAgent,
          openerInFlight ? { userTouched: false } : (userForeground ? { userTouched: true } : null)
        );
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
              markFmuGroupingTabs([tab.id]);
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
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      connectRelay();
    }
  }, delayMs);
}

async function detachIdleDebuggers(now = Date.now(), maxIdleMs = IDLE_DEBUGGER_DETACH_MS) {
  if (!chrome.debugger || typeof chrome.debugger.detach !== "function") return 0;
  let detached = 0;
  for (const tabId of Array.from(attachedDebuggers)) {
    if (tabId === activeScreencastTabId || capturingNetworkTabs.has(tabId) || cdpEventTabs.has(tabId)) continue;
    const lastUsed = debuggerLastUsedAt.get(tabId) || 0;
    if (now - lastUsed < maxIdleMs) continue;
    attachedDebuggers.delete(tabId);
    debuggerLastUsedAt.delete(tabId);
    verifiedRendererTabs.delete(tabId);
    try {
      await chrome.debugger.detach({ tabId });
      detached += 1;
    } catch (_) {}
  }
  return detached;
}

chrome.alarms.create("fmu-keepalive", { periodInMinutes: 0.25 });
chrome.alarms.onAlarm.addListener(() => {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    connectRelay();
  }
  void detachIdleDebuggers();
  void reconcileActiveAgentDownloads();
  const now = Date.now();
  if (lastCleanupPolicy.mode !== "off" && now - swStartedAt >= 60000 && now - lastAutoSweepAt >= 60000) {
    lastAutoSweepAt = now;
    void sweepAgentTabs({ policy: lastCleanupPolicy });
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

function getHostname(rawUrl) {
  try {
    const u = new URL(normalizeNavUrl(rawUrl));
    return (u.hostname || "").toLowerCase();
  } catch (_) {
    return "";
  }
}

function hasUrlScheme(rawUrl) {
  return /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(String(rawUrl || "").trim());
}

function normalizeNavUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s || s === "about:blank") return s || "about:blank";
  return hasUrlScheme(s) ? s : `https://${s}`;
}

async function findGroupWindowId(sessionName = "Agent", targetWindowId = undefined) {
  const cacheKey = targetWindowId !== undefined ? `${sessionName}@${targetWindowId}` : sessionName;
  const cachedGid = sessionGroups.get(cacheKey);
  if (cachedGid !== undefined && chrome.tabGroups && typeof chrome.tabGroups.get === "function") {
    try {
      const g = await chrome.tabGroups.get(cachedGid);
      if (g && g.windowId !== undefined && (targetWindowId === undefined || g.windowId === targetWindowId)) {
        return { groupId: g.id, windowId: g.windowId };
      }
    } catch (_) {
      sessionGroups.delete(cacheKey);
    }
  }
  if (chrome.tabGroups && typeof chrome.tabGroups.query === "function") {
    try {
      const q = { title: sessionName };
      if (targetWindowId !== undefined) q.windowId = targetWindowId;
      const existing = await chrome.tabGroups.query(q);
      if (existing && existing.length > 0) {
        const chosen = targetWindowId !== undefined
          ? existing.find(g => g.windowId === targetWindowId) || existing[0]
          : existing[0];
        if (chosen && (targetWindowId === undefined || chosen.windowId === targetWindowId)) {
          sessionGroups.set(cacheKey, chosen.id);
          sessionGroups.set(sessionName, chosen.id);
          return { groupId: chosen.id, windowId: chosen.windowId };
        }
      }
    } catch (_) {}
  }
  return { groupId: undefined, windowId: undefined };
}

async function ensureAgentGroupImpl(tabId, sessionName = "Agent", color = "blue", targetWindowId = undefined) {
  markFmuGroupingTabs([tabId]);
  await rememberAgentGroupTitle(sessionName);
  const { groupId: existingGid } = await findGroupWindowId(sessionName, targetWindowId);
  let groupId = existingGid;
  if (groupId !== undefined) {
    try {
      markFmuGroupingTabs([tabId]);
      await chrome.tabs.group({ tabIds: [tabId], groupId });
      return groupId;
    } catch (_) {
      sessionGroups.delete(sessionName);
      if (targetWindowId !== undefined) sessionGroups.delete(`${sessionName}@${targetWindowId}`);
      groupId = undefined;
    }
  }
  const groupOpts = { tabIds: [tabId] };
  if (targetWindowId !== undefined) {
    groupOpts.createProperties = { windowId: targetWindowId };
  }
  try {
    markFmuGroupingTabs([tabId]);
    groupId = await chrome.tabs.group(groupOpts);
  } catch (_) {
    markFmuGroupingTabs([tabId]);
    groupId = await chrome.tabs.group({ tabIds: [tabId] });
  }
  await chrome.tabGroups.update(groupId, {
    title: sessionName,
    color,
    collapsed: false
  });
  sessionGroups.set(sessionName, groupId);
  if (targetWindowId !== undefined) {
    sessionGroups.set(`${sessionName}@${targetWindowId}`, groupId);
  }
  return groupId;
}

async function ensureAgentGroup(tabId, sessionName = "Agent", color = "blue", targetWindowId = undefined) {
  const lockKey = String(sessionName || "Agent");
  const prev = ensureAgentGroupChains.get(lockKey) || Promise.resolve();
  const run = prev.catch(() => {}).then(() => ensureAgentGroupImpl(tabId, sessionName, color, targetWindowId));
  const settled = run.then(() => {}, () => {});
  ensureAgentGroupChains.set(lockKey, settled);
  try {
    return await run;
  } finally {
    if (ensureAgentGroupChains.get(lockKey) === settled) {
      ensureAgentGroupChains.delete(lockKey);
    }
  }
}

async function waitForTabLoad(tabId, timeoutMs = 10000, expectedUrl = "", prevUrl = "") {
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
          } catch (_) {}
        }
    } catch (_) {
      return;
    }
    await new Promise(r => setTimeout(r, 35));
  }
}

function isDebuggableTabUrl(rawUrl) {
  const u = String(rawUrl || "").trim().toLowerCase();
  if (!u || u === "about:blank") return false;
  return !u.startsWith("chrome://") && !u.startsWith("devtools://") && !u.startsWith("chrome-extension://");
}

async function waitForTabRemoved(tabId, timeoutMs = 400) {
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

async function closeChromeTabIgnoringBeforeUnload(tabId, tabObj = null) {
  if (tabId === undefined || tabId === null) return false;
  closingTabIds.add(tabId);
  stopLiveScreencast(tabId);
  try {
    let info = tabObj;
    if (!info && chrome.tabs && typeof chrome.tabs.get === "function") {
      try {
        info = await chrome.tabs.get(tabId);
      } catch (_) {
        return false;
      }
      if (!info) return false;
    }
    const rawUrl = info ? String(info.url || info.pendingUrl || "") : "";
    const canUseCdp = Boolean(
      chrome.debugger
      && typeof chrome.debugger.sendCommand === "function"
      && (!info || (!isDiscardedTab(info) && isDebuggableTabUrl(rawUrl)))
    );
    if (canUseCdp) {
      try {
        await withTimeout(ensureDebuggerAndFocusEmulation(tabId), 1500, "debugger attach timed out");
        try {
          await withTimeout(
            chrome.debugger.sendCommand({ tabId }, "Page.handleJavaScriptDialog", { accept: true }),
            350,
            "dialog dismiss timed out"
          );
        } catch (_) {}
        await withTimeout(
          chrome.debugger.sendCommand({ tabId }, "Page.close", {}),
          1500,
          "Page.close timed out"
        );
        if (await waitForTabRemoved(tabId, 400)) {
          return true;
        }
      } catch (_) {}
    }
    if (chrome.tabs && typeof chrome.tabs.remove === "function") {
      try {
        await withTimeout(chrome.tabs.remove(tabId), 2000, "chrome.tabs.remove timed out");
        return true;
      } catch (_) {
        if (canUseCdp) {
          try {
            await chrome.debugger.sendCommand({ tabId }, "Page.handleJavaScriptDialog", { accept: true });
            if (await waitForTabRemoved(tabId, 400)) return true;
          } catch (_) {}
        }
        if (removedTabIds.has(tabId)) return true;
        if (chrome.tabs && typeof chrome.tabs.get === "function") {
          try {
            const stillThere = await chrome.tabs.get(tabId);
            return !stillThere;
          } catch (_) {
            return true;
          }
        }
      }
    }
    return false;
  } finally {
    closingTabIds.delete(tabId);
  }
}

async function ensureDebuggerAndFocusEmulation(tabId) {
  debuggerLastUsedAt.set(tabId, Date.now());
  if (attachedDebuggers.has(tabId)) return;
  const inflight = attachingDebuggers.get(tabId);
  if (inflight) return await inflight;
  const p = (async () => {
    try {
      await chrome.debugger.attach({ tabId }, "1.3");
    } catch (err) {
      const msg = String((err && err.message) || err || "").toLowerCase();
      if (!msg.includes("already attached")) {
        throw err;
      }
    }
    attachedDebuggers.add(tabId);
    fetchEnabledTabs.delete(tabId);
    debuggerLastUsedAt.set(tabId, Date.now());
    const sendSafe = (method, params) =>
      chrome.debugger.sendCommand({ tabId }, method, params).catch(() => {});
    await Promise.allSettled([
      sendSafe("Emulation.setFocusEmulationEnabled", { enabled: true }),
      sendSafe("Page.setWebLifecycleState", { state: "active" }),
      sendSafe("Page.enable", {}),
      sendSafe("Page.addScriptToEvaluateOnNewDocument", { source: BLOB_REVOKE_DEFER_SCRIPT }),
      sendSafe("Runtime.enable", {}),
      sendSafe("Runtime.evaluate", { expression: BLOB_REVOKE_DEFER_SCRIPT, returnByValue: true }),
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

async function sendDebuggerCommand(tabId, method, commandParams = {}, expectedNavGen = null) {
  if (expectedNavGen !== null && tabNavGenerations.get(tabId) !== expectedNavGen) {
    const e = new Error("target document changed before debugger command");
    e.code = "TARGET_CHANGED";
    throw e;
  }
  await ensureDebuggerAndFocusEmulation(tabId);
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
      await ensureDebuggerAndFocusEmulation(tabId);
      return await chrome.debugger.sendCommand({ tabId }, method, commandParams);
    }
    throw err;
  }
}

if (chrome.debugger && chrome.debugger.onDetach) {
  chrome.debugger.onDetach.addListener((source) => {
    if (source.tabId) {
      attachedDebuggers.delete(source.tabId);
      fetchEnabledTabs.delete(source.tabId);
      capturingNetworkTabs.delete(source.tabId);
      cdpEventTabs.delete(source.tabId);
      for (const k of Array.from(capturePendingRequests.keys())) {
        if (k.startsWith(`${source.tabId}:`)) capturePendingRequests.delete(k);
      }
      debuggerLastUsedAt.delete(source.tabId);
      verifiedRendererTabs.delete(source.tabId);
      initializedRuntimeTabs.delete(source.tabId);
      bumpTabNavGeneration(source.tabId);
      if (activeScreencastTabId === source.tabId || desiredScreencastTabId === source.tabId) {
        screencastGeneration += 1;
        if (activeScreencastTabId === source.tabId) activeScreencastTabId = null;
        if (desiredScreencastTabId === source.tabId) desiredScreencastTabId = null;
        if (screencastIdleTimer) {
          clearTimeout(screencastIdleTimer);
          screencastIdleTimer = null;
        }
      }
    }
  });
}

if (chrome.tabs && chrome.tabs.onUpdated && typeof chrome.tabs.onUpdated.addListener === "function") {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
    if (changeInfo && changeInfo.url && (agentTabClaims.has(tabId) || agentTabUrls.has(Number(tabId)))) {
      rememberAgentTabUrl(tabId, changeInfo.url);
    }
    if (changeInfo && (changeInfo.status === "loading" || changeInfo.url)) {
      initializedRuntimeTabs.delete(tabId);
      bumpTabNavGeneration(tabId);
    }
    if (changeInfo && changeInfo.pinned === true) {
      const claim = agentTabClaims.get(tabId);
      if (claim && claim.opened && !claim.userTouched) {
        claim.userTouched = true;
        void saveAgentTabClaims();
        pushBridgeEvent({ type: "tabUserTouched", tabId, reason: "pinned" });
      }
    }
    if (changeInfo && changeInfo.groupId !== undefined && !isFmuGroupingTab(tabId)) {
      const claim = agentTabClaims.get(tabId);
      if (claim && claim.opened) {
        if (changeInfo.groupId === -1) {
          claim.opened = false;
          claim.userTouched = true;
          void saveAgentTabClaims();
          pushBridgeEvent({ type: "tabUserTouched", tabId, reason: "ungrouped" });
        } else {
          void (async () => {
            if (!(await isAgentGroupId(changeInfo.groupId))) {
              const cur = agentTabClaims.get(tabId);
              if (cur && cur.opened && !cur.userTouched) {
                cur.userTouched = true;
                await saveAgentTabClaims();
                pushBridgeEvent({ type: "tabUserTouched", tabId, reason: "regrouped" });
              }
            }
          })();
        }
      }
    }
  });
}

function emitTabDiagnostic(tabId, entry) {
  if (!ws || ws.readyState !== WebSocket.OPEN || !tabId || !entry) return;
  try {
    ws.send(JSON.stringify({ type: "tabDiagnostic", tabId, entry }));
  } catch (_) {}
}

function registrableSiteFromUrl(rawUrl) {
  try {
    const host = new URL(rawUrl).hostname.toLowerCase();
    const parts = host.split(".").filter(Boolean);
    if (parts.length <= 2) return host;
    const last = parts[parts.length - 1];
    const prev = parts[parts.length - 2];
    if (["uk", "au", "jp", "cn", "kr", "nz", "sg", "hk", "tw"].includes(last) && ["co", "com", "org", "net", "edu", "gov"].includes(prev)) {
      return parts.slice(-3).join(".");
    }
    return parts.slice(-2).join(".");
  } catch (_) {
    return "";
  }
}

function emitJsonEndpointHint(tabId, url, method, status, mimeType, pageUrl = "") {
  if (!ws || ws.readyState !== WebSocket.OPEN || !url || !pageUrl || !pageUrl.startsWith("http")) return;
  const s1 = registrableSiteFromUrl(url);
  const s2 = registrableSiteFromUrl(pageUrl);
  if (!s1 || !s2 || s1 !== s2) return;
  const now = Date.now();
  const last = recentJsonHintUrls.get(url) || 0;
  if (now - last < 60000) return;
  if (recentJsonHintUrls.size > 300) {
    for (const [k, ts] of recentJsonHintUrls.entries()) {
      if (now - ts >= 60000) recentJsonHintUrls.delete(k);
    }
    if (recentJsonHintUrls.size > 300) {
      const oldest = recentJsonHintUrls.keys().next().value;
      if (oldest !== undefined) recentJsonHintUrls.delete(oldest);
    }
  }
  recentJsonHintUrls.set(url, now);
  try {
    ws.send(JSON.stringify({ type: "jsonEndpointHint", tabId, url, method, status, mimeType, pageUrl }));
  } catch (_) {}
}

function emitNetworkCaptureEntry(tabId, entry) {
  if (!ws || ws.readyState !== WebSocket.OPEN || !entry) return;
  try {
    ws.send(JSON.stringify({ type: "networkCapture", tabId, entry }));
  } catch (_) {}
}

function shouldCaptureNetworkCandidate(url, method, rType) {
  if (!url || !url.startsWith("http")) return false;
  if (method === "OPTIONS") return false;
  if (rType && rType !== "Fetch" && rType !== "XHR" && rType !== "Document") return false;
  if (CAPTURE_STATIC_EXT_RE.test(url)) return false;
  return true;
}

async function finalizeCapturedNetworkRequest(tabId, reqKey) {
  const rec = capturePendingRequests.get(reqKey);
  capturePendingRequests.delete(reqKey);
  const cap = capturingNetworkTabs.get(tabId);
  if (!rec || !cap) return;
  const status = Number(rec.status || 0);
  if (status && (status < 200 || status >= 300)) return;
  const mime = String(rec.mimeType || "").toLowerCase();
  const wantBody = cap.includeBodies !== false && (
    mime.includes("json")
    || mime.includes("graphql")
    || mime.includes("text/plain")
    || mime.includes("xml")
  );
  let responseBody = null;
  if (wantBody && attachedDebuggers.has(tabId)) {
    try {
      const bRes = await chrome.debugger.sendCommand({ tabId }, "Network.getResponseBody", { requestId: rec.requestId });
      if (bRes && typeof bRes.body === "string" && !bRes.base64Encoded) {
        responseBody = bRes.body.slice(0, cap.maxBodyChars || 524288);
      }
    } catch (_) {}
  }
  const entry = {
    ts: rec.ts,
    url: rec.url,
    method: rec.method,
    status,
    mime_type: rec.mimeType || "",
    resource_type: rec.type || "",
    request_headers: rec.requestHeaders || {},
    request_body: rec.requestBody || null,
    response_body: responseBody
  };
  if (cap.records.length < (cap.maxEvents || 150)) {
    cap.records.push(entry);
  }
  emitNetworkCaptureEntry(tabId, entry);
}

async function handleBgFetch(params = {}) {
  const rawUrl = String(params.url || "").trim();
  if (!rawUrl || !/^https?:\/\//i.test(rawUrl)) {
    throw new Error("bgFetch requires an http:// or https:// URL");
  }
  const method = String(params.method || "GET").toUpperCase();
  const maxBytes = Math.max(4096, Math.min(8 * 1024 * 1024, Number(params.maxBytes || 1048576)));
  const timeoutMs = Math.max(500, Math.min(60000, Number(params.timeoutMs || 15000)));
  const credentials = params.credentials === "omit" ? "omit" : "include";
  const headers = {};
  if (params.headers && typeof params.headers === "object") {
    for (const [k, v] of Object.entries(params.headers)) {
      if (v !== undefined && v !== null) headers[String(k)] = String(v);
    }
  }
  let body = undefined;
  if (params.body !== undefined && params.body !== null && method !== "GET" && method !== "HEAD") {
    if (typeof params.body === "string") {
      body = params.body;
    } else {
      body = JSON.stringify(params.body);
      if (!Object.keys(headers).some(k => k.toLowerCase() === "content-type")) {
        headers["Content-Type"] = "application/json";
      }
    }
  }
  const t0 = Date.now();
  const ctrl = typeof AbortController === "function" ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (_) {} }, timeoutMs) : null;
  try {
    const resp = await fetch(rawUrl, {
      method,
      headers,
      body,
      credentials,
      redirect: "follow",
      signal: ctrl ? ctrl.signal : undefined
    });
    const contentType = (resp.headers && typeof resp.headers.get === "function" && resp.headers.get("content-type")) || "";
    const respHeaders = {};
    if (resp.headers && typeof resp.headers.forEach === "function") {
      resp.headers.forEach((v, k) => {
        const kl = String(k).toLowerCase();
        if (kl !== "set-cookie") respHeaders[kl] = String(v).slice(0, 300);
      });
    }
    let text = "";
    let truncated = false;
    if (resp.body && typeof resp.body.getReader === "function") {
      const reader = resp.body.getReader();
      const chunks = [];
      let total = 0;
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          if (!value || !value.byteLength) continue;
          const remaining = maxBytes - total;
          if (value.byteLength > remaining) {
            chunks.push(value.subarray(0, remaining));
            total += remaining;
            truncated = true;
            try { await reader.cancel(); } catch (_) {}
            break;
          }
          chunks.push(value);
          total += value.byteLength;
        }
      } finally {
        try { reader.releaseLock(); } catch (_) {}
      }
      const merged = new Uint8Array(total);
      let off = 0;
      for (const c of chunks) {
        merged.set(c, off);
        off += c.byteLength;
      }
      text = new TextDecoder("utf-8", { fatal: false }).decode(merged);
    } else {
      const fullText = await resp.text();
      if (fullText.length > maxBytes) {
        text = fullText.slice(0, maxBytes);
        truncated = true;
      } else {
        text = fullText;
      }
    }
    let parsedJson = null;
    if (!truncated && (contentType.toLowerCase().includes("json") || text.trimStart().startsWith("{") || text.trimStart().startsWith("["))) {
      try {
        parsedJson = JSON.parse(text);
      } catch (_) {}
    }
    const omitDupBody = parsedJson !== null && !params.includeBody;
    return {
      ok: Boolean(resp.ok),
      status: Number(resp.status || 0),
      url: String(resp.url || rawUrl),
      contentType,
      headers: respHeaders,
      body: omitDupBody ? null : text,
      rawBytes: text.length,
      json: parsedJson,
      truncated,
      ms: Date.now() - t0
    };
  } finally {
    if (timer) clearTimeout(timer);
  }
}

if (chrome.debugger && chrome.debugger.onEvent && typeof chrome.debugger.onEvent.addListener === "function") {
  chrome.debugger.onEvent.addListener((source, method, params) => {
    if (!source || !source.tabId) return;
    const tabId = source.tabId;
    if (
      cdpEventTabs.has(tabId)
      && method !== "Page.screencastFrame"
      && method !== "Fetch.requestPaused"
      && ws
      && ws.readyState === WebSocket.OPEN
    ) {
      try {
        ws.send(JSON.stringify({ type: "cdpEvent", tabId, method, params: params || {} }));
      } catch (_) {}
    }
    if (!params) return;
    if (method === "Fetch.requestPaused") {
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
    if (method === "Page.frameNavigated") {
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
      if (tabId !== activeScreencastTabId) return;
      const now = Date.now();
      if (!params.data || now - lastScreencastPushAt < 120) return;
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      lastScreencastPushAt = now;
      const meta = params.metadata || {};
      try {
        ws.send(JSON.stringify({
          type: "screencastFrame",
          tabId,
          data: params.data,
          vw: Math.round(Number(meta.deviceWidth || 0)),
          vh: Math.round(Number(meta.deviceHeight || 0)),
          ts: now
        }));
      } catch (_) {}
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
      if (status === 200 && verb === "GET" && (rType === "Fetch" || rType === "XHR") && mimeType.toLowerCase().includes("json") && u.startsWith("http")) {
        const pageUrl = String((tracked && tracked.docUrl) || agentTabUrls.get(Number(tabId)) || "");
        emitJsonEndpointHint(tabId, u, verb, status, mimeType, pageUrl);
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

function stopLiveScreencast(tabId = undefined) {
  clearPendingPreview(tabId);
  const cancelsDesired = (
    tabId === undefined
    || tabId === desiredScreencastTabId
    || (tabId === activeScreencastTabId && desiredScreencastTabId === null)
  );
  let stopGen = screencastGeneration;
  if (cancelsDesired) {
    stopGen = ++screencastGeneration;
    desiredScreencastTabId = null;
    if (screencastIdleTimer) {
      clearTimeout(screencastIdleTimer);
      screencastIdleTimer = null;
    }
  }
  const targetId = tabId !== undefined ? tabId : activeScreencastTabId;
  screencastTransitionChain = screencastTransitionChain
    .catch(() => {})
    .then(async () => {
      const idToStop = tabId !== undefined ? tabId : (targetId || activeScreencastTabId);
      if (cancelsDesired && screencastGeneration !== stopGen) {
        if (idToStop && idToStop !== activeScreencastTabId && attachedDebuggers.has(idToStop)) {
          await chrome.debugger.sendCommand({ tabId: idToStop }, "Page.stopScreencast", {}).catch(() => {});
        }
        return;
      }
      if (idToStop && attachedDebuggers.has(idToStop)) {
        await chrome.debugger.sendCommand({ tabId: idToStop }, "Page.stopScreencast", {}).catch(() => {});
      }
      if (tabId === undefined) {
        if (cancelsDesired && screencastGeneration === stopGen) {
          activeScreencastTabId = null;
        }
      } else if (activeScreencastTabId === tabId && (!cancelsDesired || screencastGeneration === stopGen)) {
        activeScreencastTabId = null;
      }
    });
  return screencastTransitionChain;
}

async function startLiveScreencast(tabId) {
  if (!tabId) return;
  clearPendingPreview();
  const myGen = ++screencastGeneration;
  desiredScreencastTabId = tabId;
  if (screencastIdleTimer) {
    clearTimeout(screencastIdleTimer);
  }
  screencastIdleTimer = setTimeout(() => {
    screencastIdleTimer = null;
    if (myGen === screencastGeneration) {
      void stopLiveScreencast();
    }
  }, 12000);
  if (screencastIdleTimer && typeof screencastIdleTimer.unref === "function") {
    screencastIdleTimer.unref();
  }
  try {
    await ensureDebuggerAndFocusEmulation(tabId);
  } catch (_) {
    if (myGen === screencastGeneration && desiredScreencastTabId === tabId) {
      desiredScreencastTabId = null;
      if (screencastIdleTimer) {
        clearTimeout(screencastIdleTimer);
        screencastIdleTimer = null;
      }
      if (activeScreencastTabId) {
        const orphanTabId = activeScreencastTabId;
        const cleanup = screencastTransitionChain
          .catch(() => {})
          .then(async () => {
            if (myGen !== screencastGeneration) return;
            const prevId = activeScreencastTabId || orphanTabId;
            if (prevId && attachedDebuggers.has(prevId)) {
              await chrome.debugger.sendCommand({ tabId: prevId }, "Page.stopScreencast", {}).catch(() => {});
            }
            if (myGen === screencastGeneration) {
              activeScreencastTabId = null;
            }
          });
        screencastTransitionChain = cleanup;
        await cleanup;
      }
    }
    return;
  }
  if (myGen !== screencastGeneration) return;
  const transition = screencastTransitionChain
    .catch(() => {})
    .then(async () => {
      if (myGen !== screencastGeneration) return;
      if (activeScreencastTabId && activeScreencastTabId !== tabId) {
        const prevTabId = activeScreencastTabId;
        activeScreencastTabId = null;
        if (attachedDebuggers.has(prevTabId)) {
          await chrome.debugger.sendCommand({ tabId: prevTabId }, "Page.stopScreencast", {}).catch(() => {});
        }
      }
      if (myGen !== screencastGeneration) return;
      if (activeScreencastTabId === tabId) return;
      try {
        await chrome.debugger.sendCommand({ tabId }, "Page.startScreencast", {
          format: "jpeg",
          quality: 66,
          maxWidth: 1440,
          maxHeight: 900,
          everyNthFrame: 1
        });
      } catch (_) {
        if (myGen === screencastGeneration && activeScreencastTabId === tabId) {
          activeScreencastTabId = null;
        }
        return;
      }
      if (myGen !== screencastGeneration) {
        if (attachedDebuggers.has(tabId)) {
          await chrome.debugger.sendCommand({ tabId }, "Page.stopScreencast", {}).catch(() => {});
        }
        return;
      }
      activeScreencastTabId = tabId;
    });
  screencastTransitionChain = transition;
  await transition;
}

async function captureViewportPreview(tabId, maxWidth = 1440, expectedPreviewGen = null) {
  if (!tabId || removedTabIds.has(tabId)) return null;
  const isStale = () => (
    removedTabIds.has(tabId)
    || (expectedPreviewGen !== null && expectedPreviewGen !== previewGeneration)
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
    } catch (_) {}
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
      lastScreencastPushAt = Date.now();
      return { jpeg: shot.data, vw, vh };
    }
    return null;
  })().catch(() => null);
  const timeout = new Promise((resolve) => {
    timeoutTimer = setTimeout(() => {
      timedOut = true;
      resolve(null);
    }, 650);
    if (timeoutTimer && typeof timeoutTimer.unref === "function") timeoutTimer.unref();
  });
  try {
    return await Promise.race([work, timeout]);
  } finally {
    if (timeoutTimer) clearTimeout(timeoutTimer);
  }
}

function clearPendingPreview(tabId = undefined) {
  if (tabId !== undefined && pendingPreviewTabId !== null && pendingPreviewTabId !== tabId) {
    return;
  }
  previewGeneration += 1;
  pendingPreviewTabId = null;
  if (pendingPreviewTimer) {
    clearTimeout(pendingPreviewTimer);
    pendingPreviewTimer = null;
  }
}

function scheduleAsyncPreviewPush(tabId, delayMs = 30) {
  if (!tabId || removedTabIds.has(tabId)) return;
  clearPendingPreview();
  const myPreviewGen = ++previewGeneration;
  pendingPreviewTabId = tabId;
  pendingPreviewTimer = setTimeout(async () => {
    pendingPreviewTimer = null;
    if (myPreviewGen !== previewGeneration || removedTabIds.has(tabId)) return;
    const prev = await captureViewportPreview(tabId, 1440, myPreviewGen);
    if (myPreviewGen !== previewGeneration || removedTabIds.has(tabId)) return;
    if (pendingPreviewTabId === tabId) pendingPreviewTabId = null;
    if (prev && prev.jpeg && ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({
          type: "screencastFrame",
          tabId,
          data: prev.jpeg,
          vw: prev.vw,
          vh: prev.vh,
          ts: Date.now()
        }));
      } catch (_) {}
    }
  }, delayMs);
  if (pendingPreviewTimer && typeof pendingPreviewTimer.unref === "function") {
    pendingPreviewTimer.unref();
  }
}

const UPLOAD_FILE_URL_ERR = 'upload failed: enable "Allow access to file URLs" for the fmu extension in chrome://extensions';

function uploadFileUrlError(inlineSkipped) {
  return new Error(inlineSkipped ? `${UPLOAD_FILE_URL_ERR}, or fix the inline fallback: ${inlineSkipped}` : UPLOAD_FILE_URL_ERR);
}

function fnv1a32(str) {
  let h = 0x811c9dc5;
  const s = String(str || "");
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

function normalizeFieldValueForCheck(str) {
  return String(str || "").replace(/[\s\-/]+/g, "");
}

const CDP_SPECIAL_KEYS = {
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

const CDP_CHAR_KEYS = {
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

function isMacHost() {
  if (typeof navigator !== "undefined") {
    const plat = `${navigator.platform || ""} ${navigator.userAgent || ""}`;
    if (plat.trim()) return /Mac|Darwin/i.test(plat);
  }
  return typeof process !== "undefined" && process.platform === "darwin";
}

function parseCdpKeySpec(rawKey) {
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

function makeTargetChangedError(sentChars, totalChars) {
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

async function dispatchCdpKey(tabId, rawKey, expectedNavGen = null) {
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

async function dispatchCdpTextKeys(tabId, text, expectedNavGen = null) {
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

async function probeAndPrepIframeInTab(tabId, opts) {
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
      } catch (_) {}
    }
    if (!tabUrl) {
      const remembered = agentTabUrls.get(Number(tabId));
      if (remembered && remembered.url) tabUrl = remembered.url;
    }
    if (tabUrl && hasUrlScheme(tabUrl)) {
      try {
        resolvedFrameSrc = new URL(resolvedFrameSrc, tabUrl).href;
      } catch (_) {}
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
    } catch (_) {}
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
      try { targetEl.focus({ preventScroll: true }); } catch (_) { try { targetEl.focus(); } catch (_) {} }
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
      } catch (_) {}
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
      try { targetEl.focus({ preventScroll: true }); } catch (_) {}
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

async function prepCdpIframeInTab(tabId, spec) {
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

async function clearCdpFocusedInput(tabId, spec) {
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

async function dispatchCdpInput(tabId, spec) {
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

const NON_EXPR_STMT_RE = /^(?:const|let|var|if|for|while|do|switch|try|throw|return|break|continue|function|class|debugger)\b/;

function isNavigationError(err) {
  const msg = String((err && err.message) || err || "").toLowerCase();
  if (
    msg.includes("inspected target navigated or closed")
    || msg.includes("inspected target navigated")
    || msg.includes("execution context was destroyed")
    || msg.includes("most likely because of a navigation")
    || msg.includes("cannot find context with specified id")
    || msg.includes("frame with the given id was not found")
    || msg.includes("frame was detached")
    || msg.includes("navigating frame was detached")
  ) {
    return true;
  }
  return msg.includes("-32000") && msg.includes("navigat");
}

async function waitForNavigationSettlement(tabId, prevUrl = "", timeoutMs = 10000) {
  if (!chrome.tabs || typeof chrome.tabs.get !== "function") {
    await new Promise(r => setTimeout(r, 80));
    try { await ensureDebuggerAndFocusEmulation(tabId); } catch (_) {}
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
  try { await ensureDebuggerAndFocusEmulation(tabId); } catch (_) {}
  return {
    alive: true,
    url: String(finalTab.url || finalTab.pendingUrl || ""),
    title: String(finalTab.title || "")
  };
}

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

function withTimeout(promise, ms, message) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        reject(new Error(message));
      }
    }, ms);
    if (timer && typeof timer.unref === "function") timer.unref();
    Promise.resolve(promise).then(
      (val) => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          resolve(val);
        }
      },
      (err) => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(err);
        }
      }
    );
  });
}

function isDiscardedTab(t) {
  return !t || t.discarded === true || t.status === "unloaded";
}

function formatExtensionInfo(ext) {
  return {
    id: String((ext && ext.id) || ""),
    name: String((ext && ext.name) || ""),
    enabled: Boolean(ext && ext.enabled),
    type: String((ext && ext.type) || ""),
    version: String((ext && ext.version) || "")
  };
}

async function getLiveTabOrThrow(tabId) {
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

async function ensureResponsiveTabDebugger(tabId, curTabUrl = "", timeoutMs = 3000) {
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
    attachedDebuggers.delete(tabId);
    debuggerLastUsedAt.delete(tabId);
    verifiedRendererTabs.delete(tabId);
    initializedRuntimeTabs.delete(tabId);
    throw err;
  }
}

async function evalInTab(tabId, expression, awaitPromise = true) {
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

async function evalStepCodeOnTab(tabId, rawCode) {
  const candidates = buildEvalCandidates(rawCode);
  let lastErr = null;
  for (let i = 0; i < candidates.length; i++) {
    const body = candidates[i];
    const expr = `(async () => {\n  const __fmuRun = async () => {\n${body}\n  };\n  const __rawVal = await __fmuRun();\n  const __val = typeof __rawVal === "function" ? await __rawVal() : __rawVal;\n  if (__val === undefined) return { __fmuEvalBox: true, hasValue: false, text: "", raw: null };\n  if (typeof __val === "string") return { __fmuEvalBox: true, hasValue: true, text: __val, raw: __val };\n  if (__val === null || typeof __val === "number" || typeof __val === "boolean") return { __fmuEvalBox: true, hasValue: true, text: String(__val), raw: __val };\n  if (typeof __val === "bigint") return { __fmuEvalBox: true, hasValue: true, text: String(__val), raw: String(__val) };\n  try {\n    const __seen = new WeakSet();\n    const __s = JSON.stringify(__val, (_k, v) => {\n      if (typeof v === "bigint") return String(v);\n      if (v && typeof v === "object") { if (__seen.has(v)) return "[Circular]"; __seen.add(v); }\n      return v;\n    });\n    if (__s !== undefined) return { __fmuEvalBox: true, hasValue: true, text: __s, raw: JSON.parse(__s) };\n  } catch (_) {}\n  const __fallback = String(__val);\n  return { __fmuEvalBox: true, hasValue: true, text: __fallback, raw: __fallback };\n})()`;
    try {
      const val = await evalInTab(tabId, expr, true);
      if (val && typeof val === "object" && val.__fmuEvalBox === true) {
        return val;
      }
      if (val === undefined) {
        return { __fmuEvalBox: true, hasValue: false, text: "", raw: null };
      }
      const txt = typeof val === "string" ? val : JSON.stringify(val);
      return { __fmuEvalBox: true, hasValue: true, text: txt, raw: val };
    } catch (err) {
      lastErr = err;
      const msg = String((err && err.message) || err || "");
      if (i + 1 < candidates.length && msg.includes("SyntaxError")) {
        continue;
      }
      throw err;
    }
  }
  if (lastErr) throw lastErr;
  return { __fmuEvalBox: true, hasValue: false, text: "", raw: null };
}

function buildUploadCandidateSelectors(selector) {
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

const FIND_FILE_INPUT_DEEP_JS = `const __findFileInputDeep = (sels, root = document, depth = 0) => {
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

async function injectInlineFilesOnTab(tabId, candidateSelectors, inlineFiles) {
  const expr = `((sels, items) => {
    ${FIND_FILE_INPUT_DEEP_JS}
    const el = __findFileInputDeep(sels);
    if (!el) return { found: false, fileCount: 0 };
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
    const count = el.files ? el.files.length : 0;
    if (count > 0) {
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }
    return { found: true, fileCount: count };
  })(${JSON.stringify(candidateSelectors)}, ${JSON.stringify(inlineFiles)})`;
  return await evalInTab(tabId, expr, false);
}

async function setInputFilesOnTab(tabId, selector, files, inlineFiles = null, inlineSkipped = "") {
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
    } catch (_) {}
    if (allowed === false) {
      if (hasInline) {
        const inlineRes = await injectInlineFilesOnTab(tabId, candidateSelectors, inlineFiles);
        if (inlineRes && inlineRes.found && Number(inlineRes.fileCount || 0) > 0) {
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
    } catch (_) {}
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
    } catch (_) {}
  }
  if (!nodeId) {
    if (deepObjectId) {
      try { await sendDebuggerCommand(tabId, "Runtime.releaseObject", { objectId: deepObjectId }); } catch (_) {}
    }
    throw new Error(`No <input type="file"> found matching ${rawSel}; refusing to fall back to an unrelated input[type="file"]`);
  }
  const dispatchSels = matchedSel ? [matchedSel, ...candidateSelectors.filter(s => s !== matchedSel)] : candidateSelectors;
  try {
    await evalInTab(
      tabId,
      `((sels) => {
        ${FIND_FILE_INPUT_DEEP_JS}
        const el = __findFileInputDeep(sels);
        if (!el) return false;
        el.__fmuUploadChangeFired = false;
        el.addEventListener("change", () => { el.__fmuUploadChangeFired = true; }, { once: true, capture: true });
        return true;
      })(${JSON.stringify(dispatchSels)})`,
      false
    );
  } catch (_) {}
  try {
    await sendDebuggerCommand(tabId, "DOM.setFileInputFiles", {
      nodeId,
      files: fileList
    });
  } finally {
    if (deepObjectId) {
      try { await sendDebuggerCommand(tabId, "Runtime.releaseObject", { objectId: deepObjectId }); } catch (_) {}
    }
  }
  const dispatchExpr = `((sels) => {
    ${FIND_FILE_INPUT_DEEP_JS}
    const el = __findFileInputDeep(sels);
    if (el && el.tagName === "INPUT" && String(el.type || "").toLowerCase() === "file") {
      const count = el.files ? el.files.length : 0;
      const changeFiredByCdp = Boolean(el.__fmuUploadChangeFired);
      try { delete el.__fmuUploadChangeFired; } catch (_) {}
      if (!changeFiredByCdp && (count > 0 || ${fileList.length === 0 ? "true" : "false"})) {
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
      }
      return { found: true, fileCount: count, changeFiredByCdp };
    }
    return { found: false, fileCount: 0, changeFiredByCdp: false };
  })(${JSON.stringify(dispatchSels)})`;
  const checkRes = await evalInTab(tabId, dispatchExpr, false);
  if (checkRes && typeof checkRes === "object" && checkRes.changeFiredByCdp === true) {
    return {
      ok: true,
      files: fileList,
      via: "cdpSetFileInputFiles",
      clearedByPage: Number(checkRes.fileCount || 0) === 0
    };
  }
  if (
    fileList.length > 0
    && checkRes !== true
    && (!checkRes || typeof checkRes !== "object" || Number(checkRes.fileCount || 0) === 0)
  ) {
    if (checkRes && typeof checkRes === "object" && checkRes.found === false) {
      throw new Error(`No <input type="file"> found matching ${rawSel}; refusing to fall back to an unrelated input[type="file"]`);
    }
    if (hasInline) {
      const inlineRes = await injectInlineFilesOnTab(tabId, [matchedSel, ...candidateSelectors], inlineFiles);
      if (inlineRes && inlineRes.found && Number(inlineRes.fileCount || 0) > 0) {
        return { ok: true, files: fileList, via: "inlineDataTransfer" };
      }
    }
    throw uploadFileUrlError(inlineSkipped);
  }
  return { ok: true, files: fileList, via: "cdpSetFileInputFiles" };
}

async function streamFilesViaHttpOnTab(tabId, selector, fileSpecs) {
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
            } catch (_) {}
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
              } catch (_) {}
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
          const hdrTimer = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (_) {} }, 5000) : null;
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
        el.files = dt.files;
        const count = el.files ? el.files.length : 0;
        if (count > 0) {
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
        }
        return { found: true, fileCount: count, totalBytes };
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
  if (Number(first.fileCount || 0) === 0) {
    throw new Error(`Streaming upload failed to bind <input type="file"> matching ${rawSel}`);
  }
  return { ok: true, fileCount: Number(first.fileCount), totalBytes: Number(first.totalBytes || 0), via: "httpStreamBlob" };
}

const PASSIVE_RPC_METHODS = new Set([
  "ping",
  "listTabs",
  "sweepTabs",
  "setTabKeep",
  "setCleanupPolicy",
  "reopenTab",
  "closeTab",
  "closeAgentTabs",
  "retireOwner",
  "closeTabGroup",
  "listExtensions",
  "setExtensionEnabled",
  "reloadExtension"
]);

async function handleRpc(msg) {
  const { id, method, params = {} } = msg;
  const rawRpcTid = params && (params.tabId !== undefined ? params.tabId : params.chromeTabId);
  const rpcTabId = (!PASSIVE_RPC_METHODS.has(method) && rawRpcTid !== undefined && rawRpcTid !== null && !Number.isNaN(Number(rawRpcTid)))
    ? Number(rawRpcTid)
    : null;
  if (rpcTabId !== null) {
    inFlightRpcCounts.set(rpcTabId, (inFlightRpcCounts.get(rpcTabId) || 0) + 1);
    touchAgentTab(rpcTabId);
  }
  try {
    if (method === "ping") {
      let allowFileSchemeAccess = null;
      if (chrome.extension && typeof chrome.extension.isAllowedFileSchemeAccess === "function") {
        try { allowFileSchemeAccess = Boolean(await chrome.extension.isAllowedFileSchemeAccess()); } catch (_) {}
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
        } catch (_) {}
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
            const dt = new DataTransfer();
            for (const f of st.files) {
              dt.items.add(new File(f.blobs, f.name, { type: f.type, lastModified: Date.now() }));
            }
            el.files = dt.files;
            const count = el.files ? el.files.length : 0;
            if (count > 0) {
              el.dispatchEvent(new Event("input", { bubbles: true }));
              el.dispatchEvent(new Event("change", { bubbles: true }));
            }
            return { found: true, fileCount: count };
          })(${JSON.stringify(candidateSelectors)}, ${JSON.stringify(String(uploadId))})`,
          false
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
        cleanupPolicy = null
      } = params;
      if (cleanupPolicy && typeof cleanupPolicy === "object") {
        lastCleanupPolicy = mergeCleanupPolicy(cleanupPolicy);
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
      const hasClaimMeta = Object.keys(claimMeta).length > 0;

      const finalizeCreateTabResult = async (baseRes) => {
        if (params.batchReq && baseRes && baseRes.tabId !== undefined) {
          const subResp = await handleRpc({
            id,
            method: "executeBatch",
            params: {
              tabId: baseRes.tabId,
              runtimeJs: params.runtimeJs,
              runtimeVersion: params.runtimeVersion,
              batchReq: params.batchReq
            }
          });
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

      const foreign = await foreignTabIds(owner);
      if (explicitChromeTabId !== undefined && explicitChromeTabId !== null) {
        const targetCid = Number(explicitChromeTabId);
        let directTab = null;
        if (chrome.tabs && typeof chrome.tabs.get === "function") {
          try { directTab = await chrome.tabs.get(targetCid); } catch (_) {}
        }
        if (!directTab && chrome.tabs && typeof chrome.tabs.query === "function") {
          const queried = (await chrome.tabs.query({})) || [];
          directTab = queried.find(t => t.id === targetCid && !foreign.has(t.id)) || null;
        }
        if (!directTab || directTab.id === undefined) {
          throw new Error(`No Chrome tab found with tabId=${targetCid}`);
        }
        const prevGroupId = directTab.groupId;
        const groupId = params.assignGroup === false
          ? directTab.groupId
          : await ensureAgentGroup(directTab.id, sessionName, color, directTab.windowId);
        await bindSessionTab(sessionId, directTab.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
        if (params.focusEmulation !== false) {
          try { await ensureDebuggerAndFocusEmulation(directTab.id); } catch (_) {}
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
        if (sessionTabs.has(sessionId)) {
          const savedId = sessionTabs.get(sessionId);
          const cand = allTabs.find(t => t.id === savedId) || null;
          if (cand && !isDiscardedTab(cand)) {
            reattachedTab = cand;
          } else if (!cand && chrome.tabs && typeof chrome.tabs.get === "function") {
            try {
              const fetched = await chrome.tabs.get(savedId);
              if (fetched && !isDiscardedTab(fetched)) reattachedTab = fetched;
            } catch (_) {}
          }
        }
        if (!reattachedTab || String(reattachedTab.url || "") === "about:blank") {
          const { groupId: existingGid } = await findGroupWindowId(sessionName, explicitWindowId);
          if (existingGid !== undefined) {
            const groupTabs = allTabs.filter(t => t.groupId === existingGid && !isDiscardedTab(t));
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
          const groupId = await ensureAgentGroup(reattachedTab.id, sessionName, color, reattachedTab.windowId);
          await bindSessionTab(sessionId, reattachedTab.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
          if (params.focusEmulation !== false) {
            try { await ensureDebuggerAndFocusEmulation(reattachedTab.id); } catch (_) {}
          }
          return await finalizeCreateTabResult({
            tabId: reattachedTab.id,
            windowId: reattachedTab.windowId,
            groupId,
            sessionName,
            reused: true,
            reattached: true,
            url: reattachedTab.url || reattachedTab.pendingUrl || "about:blank",
            title: reattachedTab.title || ""
          });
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
            const liveWfTabs = wfTabs.filter(t => !isDiscardedTab(t));
            const urlStr = String(url || "").trim();
            const urlLower = urlStr.toLowerCase();
            const exactUrlMatch = (urlStr && urlStr !== "about:blank")
              ? liveWfTabs.find(t => {
                  const tu = String(t.url || t.pendingUrl || "");
                  return tu.startsWith(urlStr) || tu.toLowerCase().includes(urlLower);
                })
              : null;
            const match = exactUrlMatch || liveWfTabs[0];
            if (match && match.id !== undefined) {
              const prevGroupId = match.groupId;
              const groupId = await ensureAgentGroup(match.id, sessionName, color, match.windowId);
              await bindSessionTab(sessionId, match.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
              const curMatchUrl = String(match.url || match.pendingUrl || "");
              const alreadyMatchesUrl = !urlStr
                || urlStr === "about:blank"
                || !hasUrlScheme(urlStr)
                || curMatchUrl === urlStr
                || curMatchUrl.startsWith(urlStr)
                || curMatchUrl.toLowerCase().includes(urlLower)
                || (getHostname(curMatchUrl) && getHostname(curMatchUrl) === getHostname(urlStr) && !navigateIfReused);
              let finalReusedUrl = curMatchUrl || urlStr;
              let finalReusedTitle = match.title || "";
              if (navigateIfReused || (!alreadyMatchesUrl && hasUrlScheme(urlStr))) {
                const targetNavUrl = normalizeNavUrl(urlStr);
                initializedRuntimeTabs.delete(match.id);
                await chrome.tabs.update(match.id, { url: targetNavUrl, active: false });
                await waitForTabLoad(match.id, timeoutMs, targetNavUrl, curMatchUrl);
                finalReusedUrl = targetNavUrl;
                if (chrome.tabs && typeof chrome.tabs.get === "function") {
                  try {
                    const rt = await chrome.tabs.get(match.id);
                    if (rt) {
                      finalReusedUrl = rt.url || rt.pendingUrl || finalReusedUrl;
                      finalReusedTitle = rt.title || finalReusedTitle;
                    }
                  } catch (_) {}
                }
              }
              if (params.focusEmulation !== false) {
                try { await ensureDebuggerAndFocusEmulation(match.id); } catch (_) {}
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
        const urlLower = String(url).toLowerCase();
        const wantHost = getHostname(url);
        const match = allTabs.find(t => {
          if (isDiscardedTab(t)) return false;
          if (explicitWindowId !== undefined && t.windowId !== explicitWindowId) return false;
          const tUrl = String(t.url || t.pendingUrl || "");
          if (tUrl.startsWith(url) || tUrl.toLowerCase().includes(urlLower)) return true;
          if (!hasUrlScheme(url) && wantHost && getHostname(tUrl) === wantHost) return true;
          return false;
        });
        if (match && match.id !== undefined) {
          const prevGroupId = match.groupId;
          const groupId = await ensureAgentGroup(match.id, sessionName, color, match.windowId);
          await bindSessionTab(sessionId, match.id, owner, prevGroupId, agent, hasClaimMeta ? claimMeta : null);
          if (params.focusEmulation !== false) {
            try { await ensureDebuggerAndFocusEmulation(match.id); } catch (_) {}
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
            if (params.focusEmulation !== false) {
              try { await ensureDebuggerAndFocusEmulation(match.id); } catch (_) {}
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
        } catch (_) {}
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
      try {
        let tab = null;
        let recycled = false;
        if (recycle !== false && navUrl && navUrl !== "about:blank") {
          const blankCand = await findRecyclableBlankTab(owner, sessionName, targetWindowId);
          if (blankCand && blankCand.id !== undefined) {
            try {
              initializedRuntimeTabs.delete(blankCand.id);
              bumpTabNavGeneration(blankCand.id);
              await chrome.tabs.update(blankCand.id, { url: navUrl, active: false });
              tab = blankCand;
              recycled = true;
            } catch (_) {
              tab = null;
            }
          }
        }
        if (!tab) {
          try {
            tab = await chrome.tabs.create(createOpts);
          } catch (err) {
            if (String(err && err.message || err).includes("No current window") && chrome.windows && typeof chrome.windows.create === "function") {
              const win = await chrome.windows.create({ url: navUrl, focused: false });
              tab = (win && Array.isArray(win.tabs) && win.tabs[0])
                ? win.tabs[0]
                : await chrome.tabs.create({ url: navUrl, active: false, windowId: win.id });
            } else {
              throw err;
            }
          }
        }
        rememberAgentTabUrl(tab.id, tab.pendingUrl || tab.url || navUrl);
        await claimTab(tab.id, owner, true, agent, hasClaimMeta ? claimMeta : null);
        const effectiveWinId = tab.windowId !== undefined ? tab.windowId : targetWindowId;
        const groupId = await ensureAgentGroup(tab.id, sessionName, color, effectiveWinId);
        await bindSessionTab(sessionId, tab.id, owner, undefined, agent, hasClaimMeta ? claimMeta : null);
        if (params.focusEmulation !== false && params.skipPreview !== true) {
          startLiveScreencast(tab.id);
        }
        if (navUrl && navUrl !== "about:blank") {
          await waitForTabLoad(tab.id, timeoutMs, navUrl);
        }
        if (params.focusEmulation !== false) {
          try { await withTimeout(ensureDebuggerAndFocusEmulation(tab.id), 2500, "debugger attach timed out"); } catch (_) {}
        }
        let finalUrl = tab.pendingUrl || tab.url || url;
        let finalTitle = tab.title || "";
        if (chrome.tabs && typeof chrome.tabs.get === "function") {
          try {
            const refreshedTab = await chrome.tabs.get(tab.id);
            if (refreshedTab) {
              finalUrl = refreshedTab.url || refreshedTab.pendingUrl || finalUrl;
              finalTitle = refreshedTab.title || finalTitle;
            }
          } catch (_) {}
        }
        rememberAgentTabUrl(tab.id, finalUrl);
        stopLiveScreencast(tab.id);
        return await finalizeCreateTabResult({
          tabId: tab.id,
          windowId: effectiveWinId,
          groupId,
          sessionName,
          ...(recycled ? { recycled: true } : {}),
          url: finalUrl,
          title: finalTitle
        });
      } finally {
        if (trackDownloadAction) endAgentDownloadAction();
      }
    }
    if (method === "navigate" || method === "goto") {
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
          } catch (_) {}
        }
        if (
          prevTab
          && !isDiscardedTab(prevTab)
          && isDebuggableTabUrl(prevUrl)
          && chrome.debugger
          && typeof chrome.debugger.sendCommand === "function"
        ) {
          try {
            await withTimeout(ensureDebuggerAndFocusEmulation(tabId), 1500, "debugger attach timed out");
            try {
              await withTimeout(
                chrome.debugger.sendCommand({ tabId }, "Page.handleJavaScriptDialog", { accept: true }),
                300,
                "dialog dismiss timed out"
              );
            } catch (_) {}
          } catch (_) {}
        }
        if (!skipPreview) {
          startLiveScreencast(tabId);
        }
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
            }
          } catch (_) {}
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
    if (method === "listTabs") {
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
        } catch (_) {}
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
          discarded: isDiscardedTab(t),
          status: String(t.status || ""),
          url: u,
          title
        });
      }
      return { id, result: { tabs: outTabs } };
    }
    if (method === "getTab") {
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
      if (explicitId !== undefined && !Number.isNaN(explicitId)) {
        match = allTabs.find(t => t.id === explicitId) || null;
        if (!match && chrome.tabs && typeof chrome.tabs.get === "function") {
          try { match = await chrome.tabs.get(explicitId); } catch (_) {}
        }
      }
      const pat = String(urlPattern || queryFilter || windowFilter || "").trim().toLowerCase();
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
            ? gTabs.filter(t => String(t.url || t.pendingUrl || "").toLowerCase().includes(pat) || String(t.title || "").toLowerCase().includes(pat))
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
          return u.toLowerCase().includes(pat) || String(t.title || "").toLowerCase().includes(pat);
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
      rememberAgentTabUrl(match.id, match.url || match.pendingUrl || "");
      if (params.assignGroup === true && sessionName) {
        try { await ensureAgentGroup(match.id, sessionName, params.color || "blue", match.windowId); } catch (_) {}
      }
      const isDiscardedMatch = isDiscardedTab(match);
      if (params.focusEmulation !== false && !isDiscardedMatch) {
        try {
          await withTimeout(
            ensureDebuggerAndFocusEmulation(match.id),
            3000,
            `Tab ${match.id} debugger attach timed out`
          );
        } catch (_) {}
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
    if (method === "getTabInfo") {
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
    if (method === "setInputFiles") {
      const { tabId, selector = "input[type='file']", files = [], inlineFiles = null, inlineSkipped = "" } = params;
      const res = await setInputFilesOnTab(tabId, selector, files, inlineFiles, inlineSkipped);
      return { id, result: res };
    }
    if (method === "evaluate") {
      const { tabId, expression, arg, runtimeInit, awaitPromise = true } = params;
      const curTab = await getLiveTabOrThrow(tabId);
      const curTabUrl = curTab ? String(curTab.url || curTab.pendingUrl || "") : "";
      rememberAgentTabUrl(tabId, curTabUrl);
      await ensureResponsiveTabDebugger(tabId, curTabUrl, 3000);
      const wrappedExpr = runtimeInit
        ? expression
        : `((__fn, __arg) => (typeof __fn === "function" ? __fn(__arg) : __fn))((${expression}), ${JSON.stringify(arg === undefined ? null : arg)})`;
      const trackDownloadAction = !runtimeInit;
      if (trackDownloadAction) beginAgentDownloadAction(tabId, curTabUrl);
      let val;
      try {
        try {
          val = await evalInTab(tabId, wrappedExpr, awaitPromise);
        } catch (evalErr) {
          if (!isNavigationError(evalErr)) throw evalErr;
          const navSt = await waitForNavigationSettlement(tabId, "", 10000);
          if (!navSt.alive) throw evalErr;
          val = await evalInTab(tabId, wrappedExpr, awaitPromise);
        }
      } finally {
        if (trackDownloadAction) endAgentDownloadAction();
      }
      return { id, result: val };
    }
    if (method === "executeBatch") {
      clearPendingPreview();
      const { tabId, runtimeJs, runtimeVersion, batchReq, ...restParams } = params;
      const reqPayload = batchReq || restParams || {};
      if (runtimeJs) {
        cachedRuntimeJs = runtimeJs;
      }
      if (runtimeVersion) {
        cachedRuntimeVersion = String(runtimeVersion);
      }
      const effectiveRuntimeJs = runtimeJs || cachedRuntimeJs;
      const effectiveRuntimeVer = String(runtimeVersion || cachedRuntimeVersion || "init");
      stopLiveScreencast(tabId);

      let navWaitMs = 0;
      let curTabUrl = "";
      const curTab = await getLiveTabOrThrow(tabId);
      if (curTab) {
        if (!curTab.active && curTab.windowId !== undefined && chrome.tabs && typeof chrome.tabs.query === "function") {
          try {
            const activeTabs = await chrome.tabs.query({ windowId: curTab.windowId, active: true });
            const act = Array.isArray(activeTabs) && activeTabs[0];
            if (act && act.id !== undefined && act.id !== tabId) {
              agentActionRestoreTab.set(curTab.windowId, act.id);
              lastActiveTabByWindow.set(curTab.windowId, act.id);
            }
          } catch (qErr) {
            console.debug("[fmu] active-tab snapshot skipped:", qErr && qErr.message ? qErr.message : qErr);
          }
        }
        curTabUrl = String(curTab.url || curTab.pendingUrl || "");
        if (curTab.status === "loading" || curTab.pendingUrl) {
          initializedRuntimeTabs.delete(tabId);
          const tNav0 = Date.now();
          await waitForTabLoad(tabId, 6000);
          navWaitMs += (Date.now() - tNav0);
          const postLoadTab = await getLiveTabOrThrow(tabId);
          if (postLoadTab) {
            curTabUrl = String(postLoadTab.url || postLoadTab.pendingUrl || curTabUrl);
          }
        }
      }
      await ensureResponsiveTabDebugger(tabId, curTabUrl, 3000);

      const injectAndRunBatch = async (payloadObj, forceReinit = false) => {
        const needsInit = forceReinit || initializedRuntimeTabs.get(tabId) !== effectiveRuntimeVer;
        if (needsInit && effectiveRuntimeJs) {
          try {
            await withTimeout(
              evalInTab(tabId, effectiveRuntimeJs, false),
              4000,
              `Tab ${tabId} (${curTabUrl || "about:blank"}) timed out during runtime injection after 4000ms; reload or reopen the tab`
            );
            initializedRuntimeTabs.set(tabId, effectiveRuntimeVer);
          } catch (rtErr) {
            if (!isNavigationError(rtErr)) throw rtErr;
            const tNav0 = Date.now();
            const navSt = await waitForNavigationSettlement(tabId, "", 8000);
            navWaitMs += (Date.now() - tNav0);
            if (!navSt.alive) throw rtErr;
            await withTimeout(
              evalInTab(tabId, effectiveRuntimeJs, false),
              4000,
              `Tab ${tabId} (${curTabUrl || "about:blank"}) timed out during runtime injection after 4000ms; reload or reopen the tab`
            );
            initializedRuntimeTabs.set(tabId, effectiveRuntimeVer);
          }
        }
        const stepBudgetMs = Array.isArray(payloadObj && payloadObj.steps)
          ? payloadObj.steps.reduce((acc, st) => {
              if (!st || typeof st !== "object") return acc;
              const op = String(st.op || st.action || "").trim().toLowerCase();
              if (op === "waitfor" || op === "wait_for" || op === "waituntil") {
                const rawT = Number(st.timeoutMs ?? (st.timeout != null ? (Number(st.timeout) > 0 && Number(st.timeout) <= 120 ? Number(st.timeout) * 1000 : Number(st.timeout)) : (st.ms ?? 5000)));
                return acc + Math.max(200, Number.isFinite(rawT) ? rawT : 5000);
              }
              if (op === "wait" || op === "sleep" || op === "delay" || op === "settle") {
                const rawMs = Number(st.ms ?? 30);
                return acc + Math.max(0, Number.isFinite(rawMs) ? rawMs : 30);
              }
              return acc;
            }, 0)
          : 0;
        const batchEvalTimeoutMs = Math.max(15000, stepBudgetMs + 10000);
        const batchExpr = `window.__fmu.executeBatch(${JSON.stringify(payloadObj || {})})`;
        try {
          return await withTimeout(
            evalInTab(tabId, batchExpr, true),
            batchEvalTimeoutMs,
            `Tab ${tabId} (${curTabUrl || "about:blank"}) timed out during executeBatch after ${batchEvalTimeoutMs}ms`
          );
        } catch (runErr) {
          const msg = String((runErr && runErr.message) || runErr || "");
          if (
            effectiveRuntimeJs
            && (msg.includes("window.__fmu") || (msg.includes("executeBatch") && (msg.includes("undefined") || msg.includes("null"))))
          ) {
            initializedRuntimeTabs.delete(tabId);
            await evalInTab(tabId, effectiveRuntimeJs, false);
            initializedRuntimeTabs.set(tabId, effectiveRuntimeVer);
            return await withTimeout(
              evalInTab(tabId, batchExpr, true),
              batchEvalTimeoutMs,
              `Tab ${tabId} (${curTabUrl || "about:blank"}) timed out during executeBatch after ${batchEvalTimeoutMs}ms`
            );
          }
          throw runErr;
        }
      };

      const isPostNavSafeOp = (op) => (
        op === "wait" || op === "sleep" || op === "delay" || op === "settle"
        || op === "waitfor" || op === "wait_for" || op === "waituntil"
        || op === "eval" || op === "evaluate"
        || op === "text" || op === "readtext" || op === "readmain"
        || op === "snapshot" || op === "diff"
      );

      const origSteps = Array.isArray(reqPayload.steps) ? reqPayload.steps : [];
      rememberAgentTabUrl(tabId, curTabUrl);
      const trackDownloadAction = origSteps.length > 0;
      if (trackDownloadAction) beginAgentDownloadAction(tabId, curTabUrl);
      try {
      const tabHost = getHostname(curTabUrl);
      if (tabHost) await loadStrictCspHosts();
      const isPureEvalOnKnownCspHost = (
        tabHost
        && strictCspHosts.has(tabHost)
        && origSteps.length > 0
        && origSteps.every(stp => {
          const op = String((stp && (stp.op || stp.action)) || "").trim().toLowerCase();
          return op === "eval" || op === "evaluate";
        })
      );

      let batchRes;
      if (isPureEvalOnKnownCspHost) {
        const preEvals = [];
        const preRaws = [];
        const preErrors = [];
        const tCsp0 = performance.now();
        for (let idx = 0; idx < origSteps.length; idx++) {
          const stp = origSteps[idx] || {};
          const code = String(stp.code ?? stp.js ?? stp.script ?? stp.expression ?? stp.value ?? stp.text ?? "");
          try {
            const evalBox = await evalStepCodeOnTab(tabId, code);
            if (evalBox && evalBox.hasValue) preEvals.push(evalBox.text);
            if (reqPayload && reqPayload.returnRawEval) {
              preRaws.push(evalBox && evalBox.hasValue ? evalBox.raw : null);
            }
          } catch (evalErr) {
            preErrors.push(`step ${idx + 1} (eval): ${(evalErr && evalErr.message) || evalErr}`);
          }
        }
        const cspExecMs = Math.round((performance.now() - tCsp0) * 100) / 100;
        if (reqPayload && reqPayload.skipSnapshot) {
          batchRes = {
            url: curTabUrl,
            title: "",
            errors: preErrors,
            evalOutputs: preEvals,
            rawEvalValues: preRaws,
            escalations: [{ reason: "eval_csp_cached", handled: true }],
            canvases: [],
            timings: { execMs: cspExecMs, settleMs: 0, snapMs: 0, totalInPageMs: cspExecMs },
            lines: []
          };
        } else {
          batchRes = await injectAndRunBatch({ ...reqPayload, steps: [], hadPreSteps: true });
          if (batchRes && typeof batchRes === "object") {
            const prevTm = batchRes.timings || {};
            batchRes.timings = {
              ...prevTm,
              execMs: Math.round(((Number(prevTm.execMs) || 0) + cspExecMs) * 100) / 100,
              totalInPageMs: Math.round(((Number(prevTm.totalInPageMs) || 0) + cspExecMs) * 100) / 100
            };
            batchRes.errors = preErrors.concat(Array.isArray(batchRes.errors) ? batchRes.errors : []);
            batchRes.evalOutputs = preEvals.concat(Array.isArray(batchRes.evalOutputs) ? batchRes.evalOutputs : []);
            batchRes.rawEvalValues = preRaws.concat(Array.isArray(batchRes.rawEvalValues) ? batchRes.rawEvalValues : []);
            batchRes.escalations = [{ reason: "eval_csp_cached", handled: true }].concat(
              Array.isArray(batchRes.escalations) ? batchRes.escalations : []
            );
          }
        }
      } else {
        const canCdpClick = Boolean(chrome.debugger && typeof chrome.debugger.sendCommand === "function");
        let curSteps = origSteps;
        let stepOffset = Number(reqPayload.stepOffset || 0);
        let hadPreSteps = Boolean(reqPayload.hadPreSteps);
        let curDiff = reqPayload.diff;
        let forceReinit = false;
        let didNavigate = false;
        const accErrors = [];
        const accEvals = [];
        const accRawVals = [];
        const accEscalations = [];
        let accExecMs = 0;
        let lastCursor = null;
        const maxSlices = Math.max(6, origSteps.length + 4);

        for (let sliceIdx = 0; sliceIdx < maxSlices; sliceIdx++) {
          const sliceReq = {
            ...reqPayload,
            steps: curSteps,
            stepOffset,
            hadPreSteps,
            cdpClick: canCdpClick
          };
          if (curDiff !== undefined) sliceReq.diff = curDiff;

          try {
            batchRes = await injectAndRunBatch(sliceReq, forceReinit);
            forceReinit = false;
          } catch (batchErr) {
            if (!isNavigationError(batchErr)) throw batchErr;
            initializedRuntimeTabs.delete(tabId);
            const tNav0 = Date.now();
            const navSt = await waitForNavigationSettlement(tabId, curTabUrl, 8000);
            navWaitMs += (Date.now() - tNav0);
            if (!navSt.alive) throw batchErr;
            curTabUrl = navSt.url || curTabUrl;
            didNavigate = true;
            forceReinit = true;
            const navIdx = curSteps.findIndex(stp => {
              const op = String((stp && (stp.op || stp.action)) || "").trim().toLowerCase();
              return op === "click" || op === "press" || op === "key" || op === "eval" || op === "evaluate" || op === "webmcp" || op === "calltool";
            });
            if (navIdx >= 0) {
              stepOffset += navIdx + 1;
              curSteps = curSteps.slice(navIdx + 1).filter(stp => {
                const op = String((stp && (stp.op || stp.action)) || "").trim().toLowerCase();
                return isPostNavSafeOp(op);
              });
            } else {
              stepOffset += curSteps.length;
              curSteps = [];
            }
            hadPreSteps = true;
            if (!reqPayload.skipSnapshot) curDiff = false;
            if (reqPayload.skipSnapshot && curSteps.length === 0) {
              batchRes = {
                didNavigate: true,
                url: navSt.url || "",
                title: navSt.title || "",
                errors: accErrors,
                evalOutputs: accEvals,
                rawEvalValues: accRawVals,
                escalations: accEscalations,
                cursor: lastCursor,
                canvases: [],
                timings: { execMs: Math.round(accExecMs * 100) / 100 },
                lines: []
              };
              break;
            }
            continue;
          }

          if (batchRes && typeof batchRes === "object") {
            if (Array.isArray(batchRes.errors)) accErrors.push(...batchRes.errors);
            if (Array.isArray(batchRes.evalOutputs)) accEvals.push(...batchRes.evalOutputs);
            if (Array.isArray(batchRes.rawEvalValues)) accRawVals.push(...batchRes.rawEvalValues);
            if (Array.isArray(batchRes.escalations)) accEscalations.push(...batchRes.escalations);
            if (batchRes.timings && typeof batchRes.timings.execMs === "number") {
              accExecMs += batchRes.timings.execMs;
            }
            if (batchRes.cursor) lastCursor = batchRes.cursor;
          }

          const cdpPt = batchRes && batchRes.cdpClick;
          const cdpInp = batchRes && batchRes.cdpInput;
          if ((cdpPt || cdpInp) && canCdpClick) {
            const clickUrl = String(batchRes.url || curTabUrl || "");
            const nextIdx = typeof batchRes.nextStepIndex === "number" ? batchRes.nextStepIndex : curSteps.length;
            stepOffset += nextIdx;
            curSteps = nextIdx < curSteps.length ? curSteps.slice(nextIdx) : [];
            hadPreSteps = true;
            const actionLabel = cdpPt ? "click" : String((cdpInp && cdpInp.kind) || "input");
            const interceptFileChooser = Boolean(cdpPt && (!curTab || !curTab.active));
            let interceptSeq = 0;
            if (interceptFileChooser) {
              interceptSeq = (fileChooserInterceptSeq.get(tabId) || 0) + 1;
              fileChooserInterceptSeq.set(tabId, interceptSeq);
              await sendDebuggerCommand(tabId, "Page.setInterceptFileChooserDialog", { enabled: true }).catch(() => {});
            }
            try {
              if (cdpPt) {
                if (batchRes.captchaClick) {
                  await dispatchHumanizedClick(tabId, cdpPt.x, cdpPt.y);
                } else {
                  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x: cdpPt.x, y: cdpPt.y, button: "none" });
                  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mousePressed", x: cdpPt.x, y: cdpPt.y, button: "left", buttons: 1, clickCount: 1 });
                  await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseReleased", x: cdpPt.x, y: cdpPt.y, button: "left", buttons: 0, clickCount: 1 });
                }
              } else if (cdpInp) {
                await dispatchCdpInput(tabId, cdpInp);
              }
            } catch (clickErr) {
              if (!isNavigationError(clickErr)) {
                accErrors.push(`step ${stepOffset} (${actionLabel}): ${(clickErr && clickErr.message) || clickErr}`);
              }
            } finally {
              if (interceptFileChooser) {
                const releaseSeq = interceptSeq;
                const timer = setTimeout(() => {
                  if (fileChooserInterceptSeq.get(tabId) !== releaseSeq) return;
                  if (attachedDebuggers.has(tabId) && chrome.debugger && typeof chrome.debugger.sendCommand === "function") {
                    chrome.debugger.sendCommand({ tabId }, "Page.setInterceptFileChooserDialog", { enabled: false }).catch(() => {});
                  }
                }, 120);
                if (timer && typeof timer.unref === "function") timer.unref();
              }
            }
            await new Promise(r => setTimeout(r, 15));
            if (chrome.tabs && typeof chrome.tabs.get === "function") {
              try {
                const postTab = await chrome.tabs.get(tabId);
                if (postTab) {
                  const postUrl = String(postTab.url || postTab.pendingUrl || "");
                  let samePath = false;
                  if (clickUrl && postUrl) {
                    try {
                      const u1 = new URL(clickUrl);
                      const u2 = new URL(postUrl);
                      samePath = (u1.origin === u2.origin && u1.pathname === u2.pathname);
                    } catch (_) {}
                  }
                  if (postTab.status === "loading" || postTab.pendingUrl || (clickUrl && postUrl && postUrl !== clickUrl && !samePath)) {
                    initializedRuntimeTabs.delete(tabId);
                    const tNav0 = Date.now();
                    const navSt = await waitForNavigationSettlement(tabId, clickUrl, 8000);
                    navWaitMs += (Date.now() - tNav0);
                    curTabUrl = navSt.url || postUrl || curTabUrl;
                    didNavigate = true;
                    forceReinit = true;
                    if (!reqPayload.skipSnapshot) curDiff = false;
                  } else if (postUrl) {
                    curTabUrl = postUrl;
                  }
                }
              } catch (_) {}
            }
            if (reqPayload.skipSnapshot && curSteps.length === 0) {
              batchRes = {
                didNavigate,
                url: curTabUrl || clickUrl,
                title: String(batchRes.title || ""),
                errors: accErrors,
                evalOutputs: accEvals,
                rawEvalValues: accRawVals,
                escalations: accEscalations,
                cursor: lastCursor,
                canvases: [],
                timings: { execMs: Math.round(accExecMs * 100) / 100 },
                lines: []
              };
              break;
            }
            continue;
          }

          if (batchRes && batchRes.navigated) {
            const navFrom = String(batchRes.url || curTabUrl || "");
            const nextIdx = typeof batchRes.nextStepIndex === "number" ? batchRes.nextStepIndex : curSteps.length;
            stepOffset += nextIdx;
            curSteps = nextIdx < curSteps.length ? curSteps.slice(nextIdx) : [];
            hadPreSteps = true;
            initializedRuntimeTabs.delete(tabId);
            const tNav0 = Date.now();
            const navSt = await waitForNavigationSettlement(tabId, navFrom, 8000);
            navWaitMs += (Date.now() - tNav0);
            curTabUrl = navSt.url || navFrom || curTabUrl;
            didNavigate = true;
            forceReinit = true;
            if (!reqPayload.skipSnapshot) curDiff = false;
            if (reqPayload.skipSnapshot && curSteps.length === 0) {
              batchRes = {
                didNavigate: true,
                url: curTabUrl,
                title: navSt.title || batchRes.title || "",
                errors: accErrors,
                evalOutputs: accEvals,
                rawEvalValues: accRawVals,
                escalations: accEscalations,
                cursor: lastCursor,
                canvases: [],
                timings: { ...(batchRes.timings || {}), execMs: Math.round(accExecMs * 100) / 100 },
                lines: []
              };
              break;
            }
            continue;
          }

          if (batchRes && typeof batchRes === "object") {
            if (didNavigate) batchRes.didNavigate = true;
            batchRes.errors = accErrors;
            batchRes.evalOutputs = accEvals;
            batchRes.rawEvalValues = accRawVals;
            batchRes.escalations = accEscalations;
            if (lastCursor && !batchRes.cursor) batchRes.cursor = lastCursor;
            if (batchRes.timings && typeof batchRes.timings === "object") {
              batchRes.timings.execMs = Math.round(accExecMs * 100) / 100;
            }
          }
          break;
        }
      }

      if (batchRes && Array.isArray(batchRes.escalations) && batchRes.escalations.length > 0) {
        const steps = (reqPayload && reqPayload.steps) || [];
        if (!Array.isArray(batchRes.evalOutputs)) batchRes.evalOutputs = [];
        if (!Array.isArray(batchRes.rawEvalValues)) batchRes.rawEvalValues = [];
        if (!Array.isArray(batchRes.errors)) batchRes.errors = [];
        let didMutate = false;
        for (const esc of batchRes.escalations) {
          if (esc.reason === "eval_csp" && !esc.handled) {
            esc.handled = true;
            didMutate = true;
            const escHost = getHostname((batchRes && batchRes.url) || curTabUrl);
            if (escHost) await rememberStrictCspHost(escHost);
            try {
              const evalBox = await evalStepCodeOnTab(tabId, esc.code);
              if (evalBox && evalBox.hasValue) {
                batchRes.evalOutputs.push(evalBox.text);
              }
              if (reqPayload && reqPayload.returnRawEval) {
                batchRes.rawEvalValues.push(evalBox && evalBox.hasValue ? evalBox.raw : null);
              }
            } catch (evalErr) {
              batchRes.errors.push(`step ${esc.step || 1} (eval): ${(evalErr && evalErr.message) || evalErr}`);
            }
          } else if (esc.reason === "wait_eval_csp" && !esc.handled) {
            esc.handled = true;
            didMutate = true;
            const escHost = getHostname((batchRes && batchRes.url) || curTabUrl);
            if (escHost) await rememberStrictCspHost(escHost);
            const timeoutMs = Math.max(0, Math.min(Number(esc.timeoutMs || 5000), 120000));
            const intervalMs = Math.max(50, Math.min(Number(esc.intervalMs || 250), 5000));
            const isChange = Boolean(esc.change);
            const tWait0 = Date.now();
            let baseText = null;
            let hasBase = false;
            let matched = false;
            let matchedBox = null;
            while (true) {
              try {
                const evalBox = await evalStepCodeOnTab(tabId, esc.code);
                if (isChange) {
                  const curTxt = evalBox && evalBox.hasValue ? String(evalBox.text) : "";
                  if (!hasBase) {
                    baseText = curTxt;
                    hasBase = true;
                  } else if (curTxt !== baseText) {
                    matched = true;
                    matchedBox = evalBox;
                    break;
                  }
                } else if (evalBox && evalBox.hasValue && Boolean(evalBox.raw)) {
                  matched = true;
                  matchedBox = evalBox;
                  break;
                }
              } catch (_) {}
              const rem = timeoutMs - (Date.now() - tWait0);
              if (rem <= 0) break;
              await new Promise(r => setTimeout(r, Math.min(intervalMs, rem)));
            }
            if (matched && matchedBox && matchedBox.hasValue) {
              if (isChange || typeof matchedBox.raw !== "boolean") {
                batchRes.evalOutputs.push(matchedBox.text);
                if (reqPayload && reqPayload.returnRawEval) {
                  batchRes.rawEvalValues.push(matchedBox.raw);
                }
              }
            } else if (!matched && !esc.optional) {
              batchRes.errors.push(`step ${esc.step || 1} (waitFor): timed out after ${timeoutMs}ms waiting for ${esc.desc || (isChange ? "js change" : "js condition")}`);
            }
          } else if (esc.reason === "file_input" && !esc.handled && !reqPayload.skipSnapshot) {
            const stepObj = steps[(esc.step || 1) - 1] || {};
            const files = stepObj.files || stepObj.value;
            if (files) {
              if (!esc.uid) {
                esc.handled = true;
                didMutate = true;
                batchRes.errors.push(
                  `step ${esc.step || 1} (upload): no <input type="file"> uid resolved for target; refusing to fall back to an unrelated input[type="file"]`
                );
              } else {
                const sel = `[data-fmu-upload-uid="${esc.uid}"]`;
                try {
                  await setInputFilesOnTab(tabId, sel, files, stepObj.inlineFiles || null, stepObj.inlineSkipped || "");
                  esc.handled = true;
                  didMutate = true;
                } catch (upErr) {
                  const upMsg = String((upErr && upErr.message) || upErr);
                  const hasInlineFiles = Array.isArray(stepObj.inlineFiles) && stepObj.inlineFiles.length > 0;
                  if (upMsg.includes("Allow access to file URLs") && !hasInlineFiles) {
                    esc.needsHostUpload = true;
                    esc.uploadError = upMsg;
                  } else {
                    esc.handled = true;
                    didMutate = true;
                    batchRes.errors.push(upMsg);
                  }
                }
              }
            }
          }
        }
        if (didMutate && !reqPayload.skipSnapshot) {
          try {
            const refreshOpts = {
              agent: (reqPayload && reqPayload.agent) || "default",
              query: (reqPayload && reqPayload.query) || "",
              fullTable: Boolean(reqPayload && reqPayload.fullTable),
              useDiff: Boolean(batchRes.useDiff)
            };
            const refreshed = await evalInTab(
              tabId,
              `window.__fmu && window.__fmu.refreshAfterOcr ? window.__fmu.refreshAfterOcr(${JSON.stringify(refreshOpts)}) : null`,
              false
            );
            if (refreshed && typeof refreshed === "object") {
              if (refreshed.crc !== undefined) batchRes.crc = refreshed.crc;
              if (refreshed.seq !== undefined) batchRes.seq = refreshed.seq;
              if (refreshed.count !== undefined) batchRes.count = refreshed.count;
              if (Array.isArray(refreshed.lines)) batchRes.lines = refreshed.lines;
            }
          } catch (_) {}
        }
      }
      if (batchRes && typeof batchRes === "object" && navWaitMs > 0) {
        batchRes.navWaitMs = Math.round(navWaitMs * 100) / 100;
      }
      if (batchRes && typeof batchRes === "object" && (!reqPayload || reqPayload.skipPreview !== true)) {
        scheduleAsyncPreviewPush(tabId);
      }
      return { id, result: batchRes };
      } finally {
        if (trackDownloadAction) endAgentDownloadAction();
      }
    }
    if (method === "capturePreview") {
      const { tabId, maxWidth = 1440 } = params;
      const preview = await captureViewportPreview(tabId, maxWidth);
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
      clearPendingPreview();
      const { tabId, sessionId, force = false } = params;
      const targetId = tabId || (sessionId ? sessionTabs.get(sessionId) : undefined);
      if (!targetId) {
        if (sessionId) sessionTabs.delete(sessionId);
        return { id, result: { closed: false } };
      }
      await loadAgentTabClaims();
      const claim = agentTabClaims.get(targetId);
      let tabObj = null;
      if (chrome.tabs && typeof chrome.tabs.get === "function") {
        try { tabObj = await chrome.tabs.get(targetId); } catch (_) {}
      }
      let canClose = Boolean(force) || Boolean(claim && claim.opened);
      if (!canClose && !claim && tabObj) {
        canClose = await isAgentGroupId(tabObj.groupId);
      }
      let protectedReason = "";
      if (canClose && !force) {
        protectedReason = await getProtectedCloseReason(targetId, tabObj, claim);
        if (protectedReason) {
          canClose = false;
        }
      }
      stopLiveScreencast(targetId);
      if (!canClose) {
        let ungrouped = false;
        const preserveClaim = Boolean(claim && (claim.opened || claim.userTouched || claim.keep));
        if (!preserveClaim && tabObj && (await isAgentGroupId(tabObj.groupId)) && chrome.tabs && typeof chrome.tabs.ungroup === "function") {
          try {
            markFmuGroupingTabs([targetId]);
            await chrome.tabs.ungroup([targetId]);
            ungrouped = true;
          } catch (_) {}
        }
        if (attachedDebuggers.has(targetId) && chrome.debugger && typeof chrome.debugger.detach === "function") {
          try { await chrome.debugger.detach({ tabId: targetId }); } catch (_) {}
        }
        attachedDebuggers.delete(targetId);
        debuggerLastUsedAt.delete(targetId);
        verifiedRendererTabs.delete(targetId);
        initializedRuntimeTabs.delete(targetId);
        if (!preserveClaim) {
          await releaseTabClaims([targetId]);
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
      const closed = await closeChromeTabIgnoringBeforeUnload(targetId, tabObj);
      if (closed) {
        attachedDebuggers.delete(targetId);
        debuggerLastUsedAt.delete(targetId);
        verifiedRendererTabs.delete(targetId);
        initializedRuntimeTabs.delete(targetId);
        await releaseTabClaims([targetId]);
        if (sessionId) sessionTabs.delete(sessionId);
        for (const [sid, tid] of sessionTabs) {
          if (tid === targetId) sessionTabs.delete(sid);
        }
      }
      return { id, result: { closed } };
    }
    if (method === "closeAgentTabs") {
      clearPendingPreview();
      const { owner = "", groupTitle = "", agent = "", keepTabIds = [], tabIds: explicitTabIds = null, force = false } = params;
      await loadAgentTabClaims();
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
      const targetIds = new Set(
        [...agentTabClaims]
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
      const ungroupIds = [];
      let liveTabIds = null;
      const liveTabById = new Map();
      const groupTitleById = new Map();
      if (chrome.tabs && typeof chrome.tabs.query === "function") {
        try {
          const allTabs = (await chrome.tabs.query({})) || [];
          liveTabIds = new Set(allTabs.filter(t => t && t.id !== undefined).map(t => t.id));
          for (const t of allTabs) {
            if (t && t.id !== undefined) liveTabById.set(t.id, t);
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
                for (const t of allTabs) {
                  if (!t || t.id === undefined || !matchingGroupIds.has(t.groupId)) continue;
                  const claim = agentTabClaims.get(t.id);
                  if (!claim) {
                    targetIds.add(t.id);
                  } else if (!claim.opened) {
                    if (claim.userTouched || claim.keep) {
                      if (!owner || !claim.owner || claim.owner === owner) ungroupIds.push(t.id);
                    } else if (!owner && !claim.owner) {
                      targetIds.add(t.id);
                    } else if (!owner || claim.owner === owner) {
                      ungroupIds.push(t.id);
                    }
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
        } catch (_) {}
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
            try { liveTab = await chrome.tabs.get(tid); } catch (_) {}
          }
          if (liveTab) liveTabById.set(tid, liveTab);
          const freshClaim = agentTabClaims.get(tid) || null;
          const protectedReason = await getProtectedCloseReason(tid, liveTab, freshClaim);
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
      const removals = await Promise.allSettled(tabIds.map(tid => closeChromeTabIgnoringBeforeUnload(tid, liveTabById.get(tid) || null)));
      const closedIds = [];
      const closedTabs = [];
      for (let i = 0; i < tabIds.length; i++) {
        const tid = tabIds[i];
        const ok = removals[i] && removals[i].status === "fulfilled" && Boolean(removals[i].value);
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
      if (filteredUngroupIds.length > 0 && chrome.tabs && typeof chrome.tabs.ungroup === "function") {
        try {
          markFmuGroupingTabs(filteredUngroupIds);
          await chrome.tabs.ungroup(filteredUngroupIds);
          ungroupedCount = filteredUngroupIds.length;
        } catch (_) {}
      }
      const closedIdSet = new Set(closedIds);
      const pruneIds = [...closedIds];
      if (liveTabIds) {
        for (const tid of agentTabClaims.keys()) {
          if (!liveTabIds.has(tid)) pruneIds.push(tid);
        }
      }
      await releaseTabClaims(pruneIds);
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
    if (method === "retireOwner") {
      const { owner, titles = [] } = params;
      await loadAgentTabClaims();
      const owned = [...agentTabClaims].filter(([, c]) => c.owner === owner);
      const blankIds = [];
      const deadIds = [];
      const ungroupIds = [];
      for (const [tid, claim] of owned) {
        try {
          const t = await chrome.tabs.get(tid);
          if (claim.opened) {
            const u = String(t.url || t.pendingUrl || "");
            if (!u || u === "about:blank" || u.startsWith("chrome://newtab")) blankIds.push(tid);
          } else if (await isAgentGroupId(t.groupId)) {
            ungroupIds.push(tid);
          }
        } catch (_) {
          deadIds.push(tid);
        }
      }
      await Promise.allSettled(blankIds.map(tid => closeChromeTabIgnoringBeforeUnload(tid)));
      if (ungroupIds.length > 0 && chrome.tabs && typeof chrome.tabs.ungroup === "function") {
        try {
          markFmuGroupingTabs(ungroupIds);
          await chrome.tabs.ungroup(ungroupIds);
        } catch (_) {}
      }
      const dropIds = new Set([...blankIds, ...deadIds]);
      let changed = false;
      for (const [tid, claim] of owned) {
        if (dropIds.has(tid) || !claim.opened) {
          changed = agentTabClaims.delete(tid) || changed;
        } else {
          agentTabClaims.set(tid, { ...normalizeClaimRecord(claim), owner: "", opened: true, agent: claim.agent || "" });
          changed = true;
        }
      }
      if (changed) await saveAgentTabClaims();
      let collapsed = 0;
      for (const title of titles) {
        for (const g of await chrome.tabGroups.query({ title })) {
          try {
            await chrome.tabGroups.update(g.id, { collapsed: true });
            collapsed += 1;
          } catch (_) {}
        }
        sessionGroups.delete(title);
      }
      return { id, result: { closedCount: blankIds.length, collapsed } };
    }
    if (method === "sweepTabs") {
      const res = await sweepAgentTabs(params || {});
      return { id, result: res };
    }
    if (method === "setCleanupPolicy") {
      if (params && params.policy && typeof params.policy === "object") {
        lastCleanupPolicy = mergeCleanupPolicy(params.policy);
      } else if (params && typeof params === "object") {
        lastCleanupPolicy = mergeCleanupPolicy(params);
      }
      if (params && params.ownerActivity && typeof params.ownerActivity === "object") {
        lastOwnerActivityMs = new Map(
          Object.entries(params.ownerActivity).map(([k, v]) => [String(k), Number(v) || 0])
        );
      }
      return { id, result: { ok: true, policy: lastCleanupPolicy } };
    }
    if (method === "setTabKeep") {
      const targetId = Number(params.tabId);
      if (!Number.isFinite(targetId) || targetId <= 0) {
        throw new Error("setTabKeep requires a valid numeric 'tabId'");
      }
      await loadAgentTabClaims();
      const prev = agentTabClaims.get(targetId);
      const nextKeep = params.keep !== undefined ? Boolean(params.keep) : true;
      const nextReason = nextKeep ? String(params.reason || params.keepReason || (prev && prev.keepReason) || "handoff") : "";
      const nextEphemeral = params.ephemeral !== undefined ? Boolean(params.ephemeral) : (nextKeep ? false : Boolean(prev && prev.ephemeral));
      if (prev) {
        prev.keep = nextKeep;
        prev.keepReason = nextReason;
        prev.ephemeral = nextEphemeral;
        prev.lastUsedAt = Date.now();
        await saveAgentTabClaims();
      } else {
        await claimTab(targetId, String(params.owner || ""), false, "", {
          keep: nextKeep,
          keepReason: nextReason,
          ephemeral: nextEphemeral
        });
      }
      return { id, result: { ok: true, tabId: targetId, keep: nextKeep, keepReason: nextReason, ephemeral: nextEphemeral } };
    }
    if (method === "reopenTab") {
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
    if (method === "closeTabGroup") {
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
        } catch (_) {}
      }
      if (!updated && typeof chrome.management.getAll === "function") {
        try {
          const all = (await chrome.management.getAll()) || [];
          updated = all.find(e => e && e.id === targetId) || null;
        } catch (_) {}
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
    if (method === "startNetworkCapture") {
      const tabId = Number(params.tabId);
      if (!Number.isFinite(tabId) || tabId <= 0) {
        throw new Error("startNetworkCapture requires a valid numeric 'tabId'");
      }
      await ensureDebuggerAndFocusEmulation(tabId);
      const maxEvents = Math.max(10, Math.min(500, Number(params.maxEvents || 150)));
      const maxBodyChars = Math.max(4096, Math.min(2097152, Number(params.maxBodyChars || 524288)));
      capturingNetworkTabs.set(tabId, {
        maxEvents,
        maxBodyChars,
        includeBodies: params.includeBodies !== false,
        startedAt: Date.now(),
        records: []
      });
      await chrome.debugger.sendCommand({ tabId }, "Network.enable", {
        maxPostDataSize: 262144,
        maxResourceBufferSize: 2097152,
        maxTotalBufferSize: 16777216
      });
      return { id, result: { ok: true, tabId, capturing: true } };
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
        } catch (_) {}
      }
      return { id, result: { ok: true, tabId, capturing: false, records: cap ? cap.records : [] } };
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
    if (rpcTabId !== null) {
      const nextCount = Math.max(0, (inFlightRpcCounts.get(rpcTabId) || 1) - 1);
      if (nextCount === 0) inFlightRpcCounts.delete(rpcTabId);
      else inFlightRpcCounts.set(rpcTabId, nextCount);
      touchAgentTab(rpcTabId);
    }
  }
}

// Reads the cross-origin reCAPTCHA challenge bframe (prompt, tile image URLs,
// tile/verify/reload rects) and maps its geometry into top-level viewport
// coordinates so trusted clicks can target individual tiles.
function fmuRecaptchaFrameProbe() {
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

async function readRecaptchaChallengeFrame(tabId) {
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
function fmuHumanMousePath(x0, y0, x1, y1) {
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

const fmuLastMousePos = new Map();
async function fmuMouseWander(tabId, tx, ty) {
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

async function dispatchHumanizedClick(tabId, x, y, opts) {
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

function connectRelay() {
  if (isConnecting || (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING))) {
    return;
  }
  isConnecting = true;
  try {
    ws = new WebSocket(relayUrl);
    ws.onopen = async () => {
      isConnecting = false;
      try {
        const extVer = (chrome.runtime && typeof chrome.runtime.getManifest === "function" && chrome.runtime.getManifest() && chrome.runtime.getManifest().version) || "0.9.0";
        let allowFileSchemeAccess = null;
        if (chrome.extension && typeof chrome.extension.isAllowedFileSchemeAccess === "function") {
          try { allowFileSchemeAccess = Boolean(await chrome.extension.isAllowedFileSchemeAccess()); } catch (_) {}
        }
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "hello", client: "fmu-mv3-extension", version: extVer, allowFileSchemeAccess }));
          if (isAgentDownloadWindowActive()) {
            for (const tid of Array.from(attachedDebuggers)) {
              void enableFetchDownloadInterception(tid);
            }
          }
        }
      } catch (_) {}
    };
    ws.onmessage = async (ev) => {
      const msg = JSON.parse(ev.data);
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
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(resp));
      }
    };
    ws.onclose = () => {
      isConnecting = false;
      ws = null;
      cdpEventTabs.clear();
      clearPendingPreview();
      void stopLiveScreencast();
      void disableAllFetchInterception();
      rejectAllPendingBridgeAcks("closed");
      void reconcileActiveAgentDownloads();
      scheduleReconnect(500);
    };
    ws.onerror = () => {
      isConnecting = false;
      ws = null;
      cdpEventTabs.clear();
      clearPendingPreview();
      void stopLiveScreencast();
      void disableAllFetchInterception();
      rejectAllPendingBridgeAcks("error");
      void reconcileActiveAgentDownloads();
      scheduleReconnect(500);
    };
  } catch (_) {
    isConnecting = false;
    ws = null;
    scheduleReconnect(800);
  }
}

connectRelay();
