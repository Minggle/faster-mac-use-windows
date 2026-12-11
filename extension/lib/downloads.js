// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import {
  attachedDebuggers,
  agentTabClaims,
  AGENT_DOWNLOAD_HOLD_MS,
  AGENT_DOWNLOAD_POST_COMPLETE_MS,
  AGENT_DOWNLOAD_MAX_BYTES,
  AGENT_DOWNLOAD_INLINE_MAX_BYTES,
  AGENT_DOWNLOAD_CHUNK_BYTES,
  AGENT_DOWNLOAD_STREAM_MAX_BYTES,
  AGENT_NETWORK_URL_TTL_MS,
  AGENT_BLOB_URL_TTL_MS,
  AGENT_FRAME_URL_TTL_MS,
  RECENT_CLOSED_AGENT_URL_TTL_MS,
  agentTabUrls,
  agentTabFrameUrls,
  recentClosedAgentUrls,
  recentAgentNetworkUrls,
  recentAgentBlobUrls,
  tabExecutionContexts,
  tabChildSessions,
  recentTabPostUrls,
  activeAgentDownloadIds,
  erasedAgentDownloadIds,
  pendingBridgeAcks,
  extState,
  pushBridgeEvent
} from "./state.js";
import { enableFetchDownloadInterception, disableAllFetchInterception } from "./debugger.js";
import { loadAgentTabClaims, isAgentGroupId } from "./tab_claims.js";

export function registrableSiteKey(host) {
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

export function extractUrlOriginInfo(rawUrl) {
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
  } catch (_) {
    return { url: s, origin: "", host: "", site: "" };
  }
  return { url: s, origin: "", host: "", site: "" };
}

export function rememberAgentTabUrl(tabId, rawUrl) {
  if (tabId === undefined || tabId === null) return;
  const info = extractUrlOriginInfo(rawUrl);
  if (!info.url || info.url === "about:blank") return;
  agentTabUrls.set(Number(tabId), { ...info, updatedAt: Date.now() });
}

export function rememberAgentFrameUrl(tabId, rawUrl) {
  if (tabId === undefined || tabId === null) return;
  const info = extractUrlOriginInfo(rawUrl);
  if (!info.url || info.url === "about:blank" || (!info.origin && !info.host)) return;
  const tid = Number(tabId);
  const now = Date.now();
  let map = agentTabFrameUrls.get(tid);
  if (!map) {
    map = new Map();
    agentTabFrameUrls.set(tid, map);
  }
  const key = info.origin || info.host || info.url;
  map.set(key, { ...info, ts: now });
  if (map.size > 32) {
    for (const [k, rec] of map) {
      if (!rec || now - rec.ts > AGENT_FRAME_URL_TTL_MS) map.delete(k);
    }
    while (map.size > 32) {
      const oldest = map.keys().next().value;
      if (oldest === undefined) break;
      map.delete(oldest);
    }
  }
}

export function rememberAgentBlobUrl(tabId, blobUrl, contextId = null, sessionId = null) {
  const u = String(blobUrl || "").trim();
  if (!u || !u.startsWith("blob:") || tabId === undefined || tabId === null) return;
  const now = Date.now();
  recentAgentBlobUrls.set(u, {
    tabId: Number(tabId),
    contextId: Number.isFinite(Number(contextId)) ? Number(contextId) : null,
    sessionId: sessionId ? String(sessionId) : null,
    ts: now
  });
  if (recentAgentBlobUrls.size > 256) {
    for (const [k, rec] of recentAgentBlobUrls) {
      if (!rec || now - rec.ts > AGENT_BLOB_URL_TTL_MS) {
        recentAgentBlobUrls.delete(k);
      }
    }
    while (recentAgentBlobUrls.size > 256) {
      const oldest = recentAgentBlobUrls.keys().next().value;
      if (oldest === undefined) break;
      recentAgentBlobUrls.delete(oldest);
    }
  }
}

export function invalidateAgentBlobContextsForTab(tabId) {
  if (tabId === undefined || tabId === null) return;
  const tid = Number(tabId);
  for (const rec of recentAgentBlobUrls.values()) {
    if (rec && rec.tabId === tid) {
      rec.contextId = null;
      rec.sessionId = null;
    }
  }
}

export function clearAgentTabDownloadState(tabId) {
  if (tabId === undefined || tabId === null) return;
  const tid = Number(tabId);
  agentTabFrameUrls.delete(tid);
  for (const [k, rec] of recentAgentBlobUrls) {
    if (rec && rec.tabId === tid) recentAgentBlobUrls.delete(k);
  }
}

export function looksLikeDirectDownloadUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!/^https?:\/\//i.test(s)) return false;
  try {
    const u = new URL(s);
    const p = (u.pathname || "").toLowerCase();
    if (/\.(?:zip|tar|gz|tgz|bz2|xz|7z|rar|csv|xlsx?|docx?|pptx?|dmg|pkg|bin|exe|iso|mp3|wav|flac|ogg|mp4|mov|mkv|webm|jsonl|parquet|pt|pth|ckpt|safetensors|onnx|apk|ipa|deb|rpm)$/i.test(p)) {
      return true;
    }
    if (/(?:^|\/)(?:download|export)(?:\/|$)/i.test(p) || u.searchParams.has("download")) {
      return true;
    }
  } catch (_) {
    return false;
  }
  return false;
}

export function rememberClosedAgentTabUrl(tabId, info) {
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

export function rememberAgentNetworkUrl(tabId, rawUrl) {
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

export async function hydrateAgentTabUrlsFromClaims() {
  extState.agentTabUrlsHydrated = true;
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
  } catch (err) {
    console.warn("[fmu] hydrateAgentTabUrls skipped:", err && err.message ? err.message : err);
  }
}

export function rememberRecentPostUrl(rawUrl) {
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

export function isRecentPostUrl(rawUrl) {
  const u = String(rawUrl || "").trim();
  if (!u) return false;
  const ts = recentTabPostUrls.get(u);
  return Boolean(ts && (Date.now() - ts) < 30000);
}

export function setDownloadUiEnabled(enabled) {
  const wantSuppressed = !enabled;
  if (extState.downloadUiSuppressed === wantSuppressed) return;
  if (!chrome.downloads) return;
  try {
    if (typeof chrome.downloads.setUiOptions === "function") {
      extState.downloadUiSuppressed = wantSuppressed;
      const res = chrome.downloads.setUiOptions({ enabled: Boolean(enabled) });
      if (res && typeof res.catch === "function") {
        res.catch(() => {
          if (extState.downloadUiSuppressed === wantSuppressed) {
            extState.downloadUiSuppressed = !wantSuppressed;
          }
        });
      }
      return;
    }
    if (typeof chrome.downloads.setShelfEnabled === "function") {
      chrome.downloads.setShelfEnabled(Boolean(enabled));
      extState.downloadUiSuppressed = wantSuppressed;
    }
  } catch (err) {
    console.warn("[fmu] setDownloadUiEnabled skipped:", err && err.message ? err.message : err);
  }
}

export function clearDownloadUiRestoreTimer() {
  if (extState.downloadUiRestoreTimer) {
    clearTimeout(extState.downloadUiRestoreTimer);
    extState.downloadUiRestoreTimer = null;
  }
}

export function restoreDownloadUiIfIdle() {
  clearDownloadUiRestoreTimer();
  if (extState.inFlightAgentDownloadActions > 0 || activeAgentDownloadIds.size > 0) return;
  const remaining = extState.downloadUiHoldUntil - Date.now();
  if (remaining > 0) {
    extState.downloadUiRestoreTimer = setTimeout(() => restoreDownloadUiIfIdle(), remaining);
    return;
  }
  setDownloadUiEnabled(true);
  void disableAllFetchInterception();
}

export function scheduleDownloadUiRestore(minDelayMs = 0) {
  clearDownloadUiRestoreTimer();
  if (extState.inFlightAgentDownloadActions > 0 || activeAgentDownloadIds.size > 0) return;
  const delay = Math.max(0, minDelayMs, extState.downloadUiHoldUntil - Date.now());
  if (delay === 0) {
    setDownloadUiEnabled(true);
    void disableAllFetchInterception();
  } else {
    extState.downloadUiRestoreTimer = setTimeout(() => restoreDownloadUiIfIdle(), delay);
  }
}

export function beginAgentDownloadAction(tabId, rawUrl = "") {
  if (tabId !== undefined && tabId !== null && rawUrl) {
    rememberAgentTabUrl(tabId, rawUrl);
  }
  extState.inFlightAgentDownloadActions += 1;
  clearDownloadUiRestoreTimer();
  setDownloadUiEnabled(false);
  if (tabId !== undefined && tabId !== null && attachedDebuggers.has(tabId)) {
    void enableFetchDownloadInterception(tabId);
  }
}

export function endAgentDownloadAction(holdMs = AGENT_DOWNLOAD_HOLD_MS) {
  extState.inFlightAgentDownloadActions = Math.max(0, extState.inFlightAgentDownloadActions - 1);
  if (holdMs > 0) {
    extState.downloadUiHoldUntil = Math.max(extState.downloadUiHoldUntil, Date.now() + holdMs);
  }
  scheduleDownloadUiRestore();
}

export function findMatchingAgentBlobInfo(item) {
  if (!item || typeof item !== "object") return null;
  const now = Date.now();
  for (const raw of [item.finalUrl, item.url]) {
    const u = String(raw || "").trim();
    if (!u || !u.startsWith("blob:")) continue;
    const rec = recentAgentBlobUrls.get(u);
    if (rec && (now - rec.ts) < AGENT_BLOB_URL_TTL_MS) {
      return rec;
    }
  }
  return null;
}

export function findMatchingAgentNetworkTabId(item) {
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

export function findMatchingAgentTabId(item) {
  if (!item || typeof item !== "object") return null;
  const blobInfo = findMatchingAgentBlobInfo(item);
  if (blobInfo !== null) return blobInfo.tabId;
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
  const isColabSandboxHost = candidates.some(
    c => c.host && c.host.endsWith(".colab.googleusercontent.com")
  );
  let hostFallback = null;
  let siteFallback = null;
  let colabFallback = null;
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
    if (isColabSandboxHost && colabFallback === null && tabInfo.host === "colab.research.google.com") {
      colabFallback = tid;
    }
    return null;
  };
  for (const [tid, tabInfo] of agentTabUrls) {
    const exact = scanEntry(tid, tabInfo);
    if (exact !== null) return exact;
  }
  const now = Date.now();
  for (const [tid, frameMap] of agentTabFrameUrls) {
    if (!frameMap) continue;
    for (const [fk, frameInfo] of frameMap) {
      if (!frameInfo || now - frameInfo.ts > AGENT_FRAME_URL_TTL_MS) {
        frameMap.delete(fk);
        continue;
      }
      const exact = scanEntry(tid, frameInfo);
      if (exact !== null) return exact;
    }
  }
  for (const [k, rec] of recentClosedAgentUrls) {
    if (!rec || now - rec.closedAt > RECENT_CLOSED_AGENT_URL_TTL_MS) {
      recentClosedAgentUrls.delete(k);
      continue;
    }
    const exact = scanEntry(rec.tabId, rec);
    if (exact !== null) return exact;
  }
  if (hostFallback !== null) return hostFallback;
  if (siteFallback !== null) return siteFallback;
  return colabFallback;
}

export function isAgentDownloadItem(item) {
  if (!item || typeof item !== "object") return false;
  if (item.id !== undefined && activeAgentDownloadIds.has(item.id)) return true;
  if (findMatchingAgentTabId(item) !== null) return true;
  const hasActionWindow = extState.inFlightAgentDownloadActions > 0 || Date.now() < extState.downloadUiHoldUntil;
  if (hasActionWindow) {
    const rawUrl = String(item.url || "").trim().toLowerCase();
    const hasReferrer = Boolean(String(item.referrer || "").trim());
    if (hasReferrer) return false;
    if (rawUrl.startsWith("blob:")) {
      return !extractUrlOriginInfo(rawUrl).origin;
    }
    return true;
  }
  return false;
}

export function safeSuggestedFilename(rawFilename) {
  const cleaned = String(rawFilename || "")
    .replace(/\\/g, "/")
    .split("/")
    .filter(seg => seg && seg !== "." && seg !== "..")
    .join("/");
  return cleaned || "download";
}

export function arrayBufferToBase64(buf) {
  const bytes = new Uint8Array(buf);
  const chunks = [];
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + step)));
  }
  return btoa(chunks.join(""));
}

export function decodeDataUrlToBase64(dataUrl) {
  const commaIdx = dataUrl.indexOf(",");
  if (commaIdx < 0) return null;
  const meta = dataUrl.slice(5, commaIdx);
  const body = dataUrl.slice(commaIdx + 1);
  if (/;base64$/i.test(meta)) {
    let normalized = body;
    if (normalized.includes("%")) {
      try {
        normalized = decodeURIComponent(normalized);
      } catch (_) {
        normalized = body;
      }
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

export async function readUrlAsBase64FromTab(tabId, targetUrl, { allFrames = false, maxBytes = AGENT_DOWNLOAD_INLINE_MAX_BYTES } = {}) {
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
          const isBlob = String(u || "").startsWith("blob:");
          let blob = isBlob
            ? ((window.__fmuBlobCache && window.__fmuBlobCache.get(u))
              || (window.__fmuCreatedBlobs && window.__fmuCreatedBlobs.get(u))
              || null)
            : null;
          if (!blob) {
            const resp = await fetch(u, { credentials: "include" });
            if (!resp.ok) return null;
            const lenHdr = Number(resp.headers && resp.headers.get ? resp.headers.get("content-length") : 0);
            if (lenHdr > streamLimit) return null;
            if (lenHdr > inlineLimit && !isBlob) {
              return { tooLarge: true, size: lenHdr };
            }
            blob = await resp.blob();
          }
          if (!blob || blob.size > streamLimit) return null;
          if (blob.size > inlineLimit) {
            if (isBlob) {
              window.__fmuBlobCache = window.__fmuBlobCache || new Map();
              window.__fmuBlobCache.set(u, blob);
              window.__fmuActiveBlobReads = window.__fmuActiveBlobReads || new Map();
              window.__fmuActiveBlobReads.set(u, (window.__fmuActiveBlobReads.get(u) || 0) + 1);
            }
            return { tooLarge: true, size: blob.size, cached: isBlob };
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

export async function readBlobSliceAsBase64FromTab(tabId, blobUrl, start, end, frameId = undefined) {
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

export async function releaseBlobFromTab(tabId, blobUrl, frameId = undefined) {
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
        if (typeof window.__fmuReleaseBlob === "function") {
          window.__fmuReleaseBlob(u);
        } else if (window.__fmuBlobCache && typeof window.__fmuBlobCache.delete === "function") {
          window.__fmuBlobCache.delete(u);
        }
      }
    });
  } catch (err) {
    console.warn("[fmu] releaseBlobInTab skipped:", err && err.message ? err.message : err);
  }
}

export function sendBridgeDownloadMessage(type, payload, timeoutMs = 25000) {
  if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN) {
    return Promise.resolve({ ok: false, error: "bridge not connected" });
  }
  const reqId = ++extState.bridgeAckSeq;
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
      extState.ws.send(JSON.stringify({ type, reqId, ...payload }));
    } catch (err) {
      clearTimeout(timer);
      done({ ok: false, error: String((err && err.message) || err) });
    }
  });
}

export function sendSaveAgentDownloadToBridge(payload, timeoutMs = 25000) {
  return sendBridgeDownloadMessage("saveAgentDownload", payload, timeoutMs);
}

export async function streamBase64ToBridge({ filename, url, tabId, dataBase64 }) {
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

export async function streamBlobUrlViaCdpContext(tabId, contextId, blobUrl, filename, sessionId = null) {
  if (
    !tabId
    || (contextId === null && !sessionId)
    || (contextId === undefined && !sessionId)
    || !blobUrl
    || !attachedDebuggers.has(Number(tabId))
    || !chrome.debugger
    || typeof chrome.debugger.sendCommand !== "function"
  ) {
    return false;
  }
  const tid = Number(tabId);
  const debuggee = sessionId ? { tabId: tid, sessionId: String(sessionId) } : { tabId: tid };
  const evalParamsBase = (contextId !== null && contextId !== undefined && Number.isFinite(Number(contextId)))
    ? { contextId: Number(contextId) }
    : {};
  const uLit = JSON.stringify(blobUrl);
  const evalInCtx = async (expression) => {
    const res = await chrome.debugger.sendCommand(debuggee, "Runtime.evaluate", {
      ...evalParamsBase,
      expression,
      awaitPromise: true,
      returnByValue: true
    });
    if (!res || res.exceptionDetails) return null;
    return res.result ? res.result.value : null;
  };
  let acquired = false;
  try {
    const probe = await evalInCtx(`(async () => {
      try {
        const u = ${uLit};
        let blob = (window.__fmuBlobCache && window.__fmuBlobCache.get(u))
          || (window.__fmuCreatedBlobs && window.__fmuCreatedBlobs.get(u))
          || null;
        if (!blob) {
          const resp = await fetch(u);
          if (!resp.ok) return null;
          blob = await resp.blob();
          window.__fmuBlobCache = window.__fmuBlobCache || new Map();
          window.__fmuBlobCache.set(u, blob);
        }
        if (!blob || blob.size > ${AGENT_DOWNLOAD_STREAM_MAX_BYTES}) return null;
        window.__fmuActiveBlobReads = window.__fmuActiveBlobReads || new Map();
        window.__fmuActiveBlobReads.set(u, (window.__fmuActiveBlobReads.get(u) || 0) + 1);
        if (blob.size <= ${AGENT_DOWNLOAD_INLINE_MAX_BYTES}) {
          const dataUrl = await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onloadend = () => resolve(typeof reader.result === "string" ? reader.result : "");
            reader.onerror = () => resolve("");
            reader.readAsDataURL(blob);
          });
          const idx = dataUrl.indexOf(",");
          return idx >= 0 ? { b64: dataUrl.slice(idx + 1), size: blob.size } : null;
        }
        return { tooLarge: true, size: blob.size };
      } catch (_) {
        return null;
      }
    })()`);
    if (!probe || typeof probe !== "object") return false;
    acquired = true;
    if (typeof probe.b64 === "string") {
      return await streamBase64ToBridge({ filename, url: blobUrl, tabId: tid, dataBase64: probe.b64 });
    }
    if (probe.tooLarge && probe.size > 0) {
      const startAck = await sendBridgeDownloadMessage("saveAgentDownloadStart", { filename, url: blobUrl, tabId: tid });
      if (!startAck || !startAck.ok || !startAck.transferId) return false;
      const transferId = startAck.transferId;
      try {
        for (let off = 0; off < probe.size; off += AGENT_DOWNLOAD_CHUNK_BYTES) {
          const end = Math.min(probe.size, off + AGENT_DOWNLOAD_CHUNK_BYTES);
          const chunkB64 = await evalInCtx(`(async () => {
            try {
              const u = ${uLit};
              let blob = window.__fmuBlobCache && window.__fmuBlobCache.get(u);
              if (!blob) {
                const resp = await fetch(u);
                if (!resp.ok) return null;
                blob = await resp.blob();
                window.__fmuBlobCache = window.__fmuBlobCache || new Map();
                window.__fmuBlobCache.set(u, blob);
              }
              const slice = blob.slice(${off}, ${end});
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
          })()`);
          if (typeof chunkB64 !== "string") {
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
      }
    }
    return false;
  } catch (_) {
    return false;
  } finally {
    if (acquired) {
      try {
        await chrome.debugger.sendCommand(debuggee, "Runtime.evaluate", {
          ...evalParamsBase,
          expression: `(() => { try { const u = ${uLit}; if (typeof window.__fmuReleaseBlob === "function") window.__fmuReleaseBlob(u); else if (window.__fmuBlobCache) window.__fmuBlobCache.delete(u); } catch (_) {} })()`,
          returnByValue: true
        });
      } catch (err) {
        console.warn("[fmu] CDP blob release skipped:", err && err.message ? err.message : err);
      }
    }
  }
}

export async function streamBlobUrlFromTabToBridge(tabId, blobUrl, filename, contextId = null, sessionId = null) {
  if (!blobUrl) return false;
  if (tabId && ((contextId !== null && contextId !== undefined) || sessionId)) {
    const savedViaCdp = await streamBlobUrlViaCdpContext(tabId, contextId, blobUrl, filename, sessionId);
    if (savedViaCdp) return true;
  }
  const candidates = [];
  if (tabId) candidates.push(Number(tabId));
  for (const candId of agentTabUrls.keys()) {
    if (!candidates.includes(Number(candId))) candidates.push(Number(candId));
  }
  // Probe live OOPIF child sessions & CDP execution contexts (reaches opaque sandboxed blob:null/ iframes)
  for (const tid of candidates) {
    if (!attachedDebuggers.has(tid)) continue;
    const childSessions = tabChildSessions.get(tid);
    if (childSessions && childSessions.size > 0) {
      for (const sid of Array.from(childSessions)) {
        if (tabId && Number(tabId) === tid && sessionId && sid === sessionId) continue;
        const savedViaChild = await streamBlobUrlViaCdpContext(tid, null, blobUrl, filename, sid);
        if (savedViaChild) return true;
      }
    }
    const ctxSet = tabExecutionContexts.get(tid);
    if (!ctxSet || ctxSet.size === 0) continue;
    for (const ctxId of Array.from(ctxSet)) {
      if (tabId && Number(tabId) === tid && !sessionId && contextId !== null && Number(contextId) === ctxId) continue;
      const savedViaCtx = await streamBlobUrlViaCdpContext(tid, ctxId, blobUrl, filename, null);
      if (savedViaCtx) return true;
    }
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

export async function streamWorkerFetchToBridge(rawUrl, filename, tabId) {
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
            try { await reader.cancel(); } catch (err) { console.warn("[fmu] download stream cancel failed:", err && err.message ? err.message : err); }
            await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
            return false;
          }
          buffered.push(value);
          bufferedLen += value.byteLength;
          if (bufferedLen >= AGENT_DOWNLOAD_CHUNK_BYTES) {
            if (!(await flushBuffer())) {
              try { await reader.cancel(); } catch (err) { console.warn("[fmu] download stream cancel failed:", err && err.message ? err.message : err); }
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
      try { await reader.cancel(); } catch (err) { console.warn("[fmu] download stream cancel failed:", err && err.message ? err.message : err); }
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

export function rejectAllPendingBridgeAcks(reason = "disconnected") {
  for (const [reqId, waiter] of Array.from(pendingBridgeAcks.entries())) {
    pendingBridgeAcks.delete(reqId);
    try { waiter({ ok: false, error: reason }); } catch (err) { console.warn("[fmu] pending ack waiter threw:", err && err.message ? err.message : err); }
  }
}

export async function cancelAndEraseAgentDownload(downloadId) {
  if (downloadId === undefined || downloadId === null) return false;
  activeAgentDownloadIds.delete(downloadId);
  if (chrome.downloads && typeof chrome.downloads.cancel === "function") {
    try { await chrome.downloads.cancel(downloadId); } catch (err) { console.warn("[fmu] downloads.cancel skipped:", err && err.message ? err.message : err); }
  }
  let needsRetryErase = false;
  if (chrome.downloads && typeof chrome.downloads.erase === "function") {
    try {
      const erased = await chrome.downloads.erase({ id: downloadId });
      if (Array.isArray(erased) && !erased.includes(downloadId)) {
        needsRetryErase = true;
      }
    } catch (_) {
      needsRetryErase = true;
    }
  }
  if (needsRetryErase) {
    erasedAgentDownloadIds.add(downloadId);
    if (erasedAgentDownloadIds.size > 128) {
      const oldest = erasedAgentDownloadIds.values().next().value;
      if (oldest !== undefined) erasedAgentDownloadIds.delete(oldest);
    }
  }
  return needsRetryErase;
}

export async function retryEraseAgentDownload(downloadId) {
  if (downloadId === undefined || downloadId === null || !erasedAgentDownloadIds.has(downloadId)) return;
  if (!chrome.downloads || typeof chrome.downloads.erase !== "function") {
    erasedAgentDownloadIds.delete(downloadId);
    return;
  }
  try {
    const erased = await chrome.downloads.erase({ id: downloadId });
    if (!Array.isArray(erased) || erased.includes(downloadId)) {
      erasedAgentDownloadIds.delete(downloadId);
    }
  } catch (err) {
    console.warn("[fmu] retryEraseAgentDownload skipped:", err && err.message ? err.message : err);
  }
}

export async function saveAgentDownloadViaBridge(item, filename) {
  if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN) return false;
  const rawUrl = String(item.finalUrl || item.url || "").trim();
  if (!rawUrl || isRecentPostUrl(rawUrl) || isRecentPostUrl(item.url)) return false;
  const blobInfo = findMatchingAgentBlobInfo(item);
  const tabId = blobInfo ? blobInfo.tabId : findMatchingAgentTabId(item);
  let saved = false;
  if (rawUrl.startsWith("data:")) {
    const dataBase64 = decodeDataUrlToBase64(rawUrl);
    if (dataBase64 !== null) {
      saved = await streamBase64ToBridge({ filename, url: rawUrl, tabId, dataBase64 });
    }
  } else if (rawUrl.startsWith("blob:")) {
    saved = await streamBlobUrlFromTabToBridge(
      tabId,
      rawUrl,
      filename,
      blobInfo ? blobInfo.contextId : null,
      blobInfo ? blobInfo.sessionId : null
    );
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
  await cancelAndEraseAgentDownload(item.id);
  extState.downloadUiHoldUntil = Math.max(extState.downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
  scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
  return true;
}

export function getHeaderValueCI(headers, name) {
  if (!Array.isArray(headers)) return "";
  const want = String(name || "").toLowerCase();
  for (const h of headers) {
    if (h && String(h.name || "").toLowerCase() === want) {
      return String(h.value || "");
    }
  }
  return "";
}

export function parseContentDispositionFilename(cd) {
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

export function inferFilenameFromUrlAndMime(rawUrl, mimeType) {
  try {
    const u = new URL(String(rawUrl || ""));
    const segs = u.pathname.split("/").filter(Boolean);
    if (segs.length > 0) {
      const last = decodeURIComponent(segs[segs.length - 1]);
      if (last && last.includes(".")) return safeSuggestedFilename(last);
    }
  } catch (err) {
    console.warn("[fmu] filename URL parse fallback:", err && err.message ? err.message : err);
  }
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

export function isDownloadDocumentResponse(tabId, params) {
  if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN) return null;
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
    || ct === "application/binary"
    || ct === "application/force-download"
    || ct === "application/x-download"
    || ct === "application/zip"
    || ct === "application/gzip"
    || ct === "application/x-gzip"
    || ct === "application/x-tar"
    || ct === "application/tar"
    || ct === "application/x-bzip2"
    || ct === "application/x-xz"
    || ct === "application/x-7z-compressed"
    || ct === "application/vnd.rar"
    || ct === "application/x-rar-compressed"
    || ct === "text/csv"
    || ct === "application/vnd.ms-excel"
    || ct.startsWith("application/vnd.openxmlformats-officedocument.")
  );
  if (!isAttachment && !isDownloadMime) return null;
  // Do not hijack manual user downloads on unclaimed/unhydrated or idle user-opened tabs
  const claim = agentTabClaims.get(tabId);
  const hasActionWindow = extState.inFlightAgentDownloadActions > 0 || Date.now() < extState.downloadUiHoldUntil;
  if ((!claim || !claim.opened) && !hasActionWindow) return null;
  const reqUrl = String((params.request && params.request.url) || "");
  const method = String((params.request && params.request.method) || "GET").toUpperCase();
  const clRaw = getHeaderValueCI(headers, "content-length");
  const clNum = clRaw ? Number(clRaw) : 0;
  const contentLength = Number.isFinite(clNum) && clNum > 0 ? clNum : 0;
  const filename = parseContentDispositionFilename(cd) || inferFilenameFromUrlAndMime(reqUrl, ct);
  return { filename, url: reqUrl, contentLength, method };
}

export function continuePausedFetchRequest(tabId, requestId) {
  if (!chrome.debugger || typeof chrome.debugger.sendCommand !== "function") return;
  chrome.debugger.sendCommand({ tabId }, "Fetch.continueResponse", { requestId }).catch(() => {
    chrome.debugger.sendCommand({ tabId }, "Fetch.continueRequest", { requestId }).catch(() => {});
  });
}

export async function streamFetchResponseToBridge(tabId, requestId, match) {
  if (!chrome.debugger || typeof chrome.debugger.sendCommand !== "function") {
    return { taken: false, saved: false };
  }
  let streamHandle = null;
  try {
    const takeRes = await chrome.debugger.sendCommand({ tabId }, "Fetch.takeResponseBodyAsStream", { requestId });
    streamHandle = takeRes && typeof takeRes.stream === "string" && takeRes.stream ? takeRes.stream : null;
  } catch (_) {
    streamHandle = null;
  }
  if (!streamHandle) {
    return { taken: false, saved: false };
  }
  let transferId = null;
  let totalBytes = 0;
  try {
    const startAck = await sendBridgeDownloadMessage("saveAgentDownloadStart", {
      filename: match.filename,
      url: match.url,
      tabId
    });
    if (!startAck || !startAck.ok || !startAck.transferId) {
      return { taken: true, saved: false };
    }
    transferId = startAck.transferId;
    while (true) {
      const readRes = await chrome.debugger.sendCommand({ tabId }, "IO.read", {
        handle: streamHandle,
        size: AGENT_DOWNLOAD_CHUNK_BYTES
      });
      const chunkStr = readRes && typeof readRes.data === "string" ? readRes.data : "";
      if (chunkStr) {
        let dataBase64;
        if (readRes.base64Encoded) {
          dataBase64 = chunkStr;
          totalBytes += Math.floor((chunkStr.length * 3) / 4);
        } else {
          const bytes = new TextEncoder().encode(chunkStr);
          totalBytes += bytes.byteLength;
          dataBase64 = arrayBufferToBase64(bytes.buffer);
        }
        if (totalBytes > AGENT_DOWNLOAD_STREAM_MAX_BYTES) {
          await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
          transferId = null;
          return { taken: true, saved: false };
        }
        const cAck = await sendBridgeDownloadMessage("saveAgentDownloadChunk", { transferId, dataBase64 });
        if (!cAck || !cAck.ok) {
          await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
          transferId = null;
          return { taken: true, saved: false };
        }
      }
      if (!readRes || readRes.eof) break;
    }
    const endAck = await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: false });
    transferId = null;
    return { taken: true, saved: Boolean(endAck && endAck.ok) };
  } catch (_) {
    if (transferId) {
      await sendBridgeDownloadMessage("saveAgentDownloadEnd", { transferId, abort: true }, 5000);
    }
    return { taken: true, saved: false };
  } finally {
    try {
      await chrome.debugger.sendCommand({ tabId }, "IO.close", { handle: streamHandle });
    } catch (err) {
      console.warn("[fmu] IO.close skipped:", err && err.message ? err.message : err);
    }
  }
}

export function handleFetchRequestPaused(tabId, params) {
  const requestId = params && params.requestId;
  if (!requestId) return;
  const match = isDownloadDocumentResponse(tabId, params);
  if (!match) {
    continuePausedFetchRequest(tabId, requestId);
    return;
  }
  if (match.contentLength > AGENT_DOWNLOAD_STREAM_MAX_BYTES) {
    continuePausedFetchRequest(tabId, requestId);
    return;
  }
  void (async () => {
    let saved = false;
    let streamTaken = false;
    try {
      if (match.contentLength > AGENT_DOWNLOAD_MAX_BYTES) {
        // Large (>50MB) response: only stream via CDP IO.read (never buffer whole body in RAM).
        const streamRes = await streamFetchResponseToBridge(tabId, requestId, match);
        streamTaken = streamRes.taken;
        saved = streamRes.saved;
        if (streamTaken) {
          clearDownloadUiRestoreTimer();
          setDownloadUiEnabled(false);
        }
      } else {
        clearDownloadUiRestoreTimer();
        setDownloadUiEnabled(false);
        if (match.contentLength === 0 || match.contentLength > AGENT_DOWNLOAD_INLINE_MAX_BYTES) {
          const streamRes = await streamFetchResponseToBridge(tabId, requestId, match);
          streamTaken = streamRes.taken;
          saved = streamRes.saved;
        }
        if (!streamTaken) {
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
        }
      }
    } catch (_) {
      saved = false;
    }
    if (saved) {
      extState.downloadUiHoldUntil = Math.max(extState.downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
      scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
      try {
        await chrome.debugger.sendCommand({ tabId }, "Fetch.failRequest", {
          requestId,
          errorReason: "Aborted"
        });
      } catch (_) {
        continuePausedFetchRequest(tabId, requestId);
      }
    } else if (streamTaken) {
      // Once Fetch.takeResponseBodyAsStream has been called, the response cannot be continued as-is.
      scheduleDownloadUiRestore();
      pushBridgeEvent({
        type: "agentDownloadFailed",
        filename: match.filename,
        url: match.url,
        tabId,
        reason: "fetch_stream_capture_failed"
      });
      try {
        await chrome.debugger.sendCommand({ tabId }, "Fetch.failRequest", {
          requestId,
          errorReason: "Aborted"
        });
      } catch (err) {
        console.warn("[fmu] Fetch.failRequest skipped:", err && err.message ? err.message : err);
      }
    } else {
      scheduleDownloadUiRestore();
      continuePausedFetchRequest(tabId, requestId);
    }
  })();
}

export async function reconcileActiveAgentDownloads() {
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

export function handleAgentDownloadDeterminingFilename(item, suggest) {
  if (item.id !== undefined) activeAgentDownloadIds.add(item.id);
  clearDownloadUiRestoreTimer();
  setDownloadUiEnabled(false);
  const filename = safeSuggestedFilename(item.filename);
  if (extState.ws && extState.ws.readyState === WebSocket.OPEN) {
    void (async () => {
      let savedByBridge = false;
      try {
        savedByBridge = await saveAgentDownloadViaBridge(item, filename);
      } catch (_) {
        savedByBridge = false;
      }
      if (savedByBridge) {
        try { suggest(); } catch (err) { console.warn("[fmu] download suggest() skipped:", err && err.message ? err.message : err); }
        void retryEraseAgentDownload(item.id);
        return;
      }
      if (extState.promptForDownload) {
        // Chrome's "Ask where to save each file" is enabled: calling suggest({conflictAction:"uniquify"})
        // still pops up a sticky macOS Save As sheet that blocks Chrome indefinitely. Cancel instead.
        await cancelAndEraseAgentDownload(item.id);
        pushBridgeEvent({
          type: "agentDownloadFailed",
          filename,
          url: String(item.finalUrl || item.url || ""),
          tabId: findMatchingAgentTabId(item),
          reason: "bridge_capture_failed_prompt_suppressed"
        });
        extState.downloadUiHoldUntil = Math.max(extState.downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
        scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
        try { suggest(); } catch (err) { console.warn("[fmu] download suggest() skipped:", err && err.message ? err.message : err); }
        void retryEraseAgentDownload(item.id);
        return;
      }
      try {
        suggest({ filename, conflictAction: "uniquify" });
      } catch (err) {
        console.warn("[fmu] download suggest(filename) skipped:", err && err.message ? err.message : err);
      }
    })();
    return true;
  }
  if (extState.promptForDownload) {
    void (async () => {
      await cancelAndEraseAgentDownload(item.id);
      extState.downloadUiHoldUntil = Math.max(extState.downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
      scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
      try { suggest(); } catch (err) { console.warn("[fmu] download suggest() skipped:", err && err.message ? err.message : err); }
      void retryEraseAgentDownload(item.id);
    })();
    return true;
  }
  suggest({ filename, conflictAction: "uniquify" });
  return false;
}

export function registerDownloadListeners() {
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
        const rawUrl = String((item && (item.finalUrl || item.url)) || "").trim();
        const isBlobUrl = rawUrl.toLowerCase().startsWith("blob:");
        const needsHydrate = !extState.agentTabUrlsHydrated
          || (agentTabUrls.size === 0 && extState.ws && extState.ws.readyState === WebSocket.OPEN);
        if (needsHydrate || (isBlobUrl && agentTabUrls.size > 0 && extState.ws && extState.ws.readyState === WebSocket.OPEN)) {
          void (async () => {
            if (needsHydrate) {
              await hydrateAgentTabUrlsFromClaims();
            }
            if (isAgentDownloadItem(item)) {
              handleAgentDownloadDeterminingFilename(item, suggest);
              return;
            }
            // Delayed blob: downloads from cross-origin/sandboxed iframes (e.g. Colab files.download()
            // finishing >5m after idle debugger detach) carry empty referrer and a unique 128-bit UUID
            // scoped strictly to the creating frame. Probing claimed agent tabs has zero false positives.
            if (isBlobUrl && agentTabUrls.size > 0 && extState.ws && extState.ws.readyState === WebSocket.OPEN) {
              const filename = safeSuggestedFilename(item.filename);
              let saved = false;
              try {
                saved = await streamBlobUrlFromTabToBridge(null, rawUrl, filename);
              } catch (_) {
                saved = false;
              }
              if (saved) {
                clearDownloadUiRestoreTimer();
                setDownloadUiEnabled(false);
                await cancelAndEraseAgentDownload(item.id);
                extState.downloadUiHoldUntil = Math.max(extState.downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
                scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
                try { suggest(); } catch (err) { console.warn("[fmu] download suggest() skipped:", err && err.message ? err.message : err); }
                void retryEraseAgentDownload(item.id);
                return;
              }
            }
            try { suggest(); } catch (err) { console.warn("[fmu] download suggest() skipped:", err && err.message ? err.message : err); }
          })();
          return true;
        }
        suggest();
      });
    }
    if (chrome.downloads.onChanged && typeof chrome.downloads.onChanged.addListener === "function") {
      chrome.downloads.onChanged.addListener(delta => {
        if (!delta || delta.id === undefined) return;
        const nextState = delta.state && delta.state.current;
        if (nextState === "interrupted" && erasedAgentDownloadIds.has(delta.id)) {
          void retryEraseAgentDownload(delta.id);
        }
        if (!activeAgentDownloadIds.has(delta.id)) return;
        if (nextState === "complete" || nextState === "interrupted") {
          activeAgentDownloadIds.delete(delta.id);
          extState.downloadUiHoldUntil = Math.max(extState.downloadUiHoldUntil, Date.now() + AGENT_DOWNLOAD_POST_COMPLETE_MS);
          scheduleDownloadUiRestore(AGENT_DOWNLOAD_POST_COMPLETE_MS);
        }
      });
    }
  }
}
