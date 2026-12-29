// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import {
  attachedDebuggers,
  capturingNetworkTabs,
  capturePendingRequests,
  recentJsonHintUrls,
  CAPTURE_STATIC_EXT_RE,
  extState,
  pushBridgeEvent
} from "./state.js";

export function emitTabDiagnostic(tabId, entry) {
  if (!tabId || !entry) return;
  pushBridgeEvent({ type: "tabDiagnostic", tabId, entry });
}

export function registrableSiteFromUrl(rawUrl) {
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

export function emitJsonEndpointHint(tabId, url, method, status, mimeType, pageUrl = "", extra = null) {
  if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN || !url || !pageUrl || !pageUrl.startsWith("http")) return;
  const s1 = registrableSiteFromUrl(url);
  const s2 = registrableSiteFromUrl(pageUrl);
  if (!s1 || !s2 || s1 !== s2) return;
  const dedupKey = extra && extra.requestBody ? `${method}:${url}:${String(extra.requestBody).slice(0, 120)}` : url;
  const now = Date.now();
  const last = recentJsonHintUrls.get(dedupKey) || 0;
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
  recentJsonHintUrls.set(dedupKey, now);
  const payload = { type: "jsonEndpointHint", tabId, url, method, status, mimeType, pageUrl };
  if (extra && typeof extra === "object") {
    if (extra.requestBody !== undefined && extra.requestBody !== null) payload.requestBody = extra.requestBody;
  }
  pushBridgeEvent(payload);
}

export function isReadGuardAllowedRequest(method, postData) {
  const m = String(method || "GET").toUpperCase();
  if (m === "GET" || m === "HEAD" || m === "OPTIONS") return true;
  if (m === "POST" && typeof postData === "string" && postData.trimStart().startsWith("{")) {
    try {
      const parsed = JSON.parse(postData);
      if (parsed && typeof parsed === "object") {
        const q = String(parsed.query || "").trimStart();
        if (q.startsWith("query") && !/\bmutation\b/i.test(q.slice(0, 120))) return true;
      }
    } catch (_) {
      return false;
    }
  }
  return false;
}

export async function handleReadGuardFetchPaused(tabId, params) {
  const reqId = params && params.requestId;
  if (!reqId) return;
  const req = (params && params.request) || {};
  const allowed = isReadGuardAllowedRequest(req.method, req.postData);
  const cap = capturingNetworkTabs.get(tabId);
  if (!allowed) {
    if (cap) {
      cap.blockedWrites = cap.blockedWrites || [];
      cap.blockedWrites.push({ method: String(req.method || ""), url: String(req.url || "") });
    }
    await chrome.debugger.sendCommand({ tabId }, "Fetch.failRequest", {
      requestId: reqId,
      errorReason: "BlockedByClient"
    }).catch(() => {});
    return;
  }
  await chrome.debugger.sendCommand({ tabId }, "Fetch.continueRequest", { requestId: reqId }).catch(() => {});
}

export function emitNetworkCaptureEntry(tabId, entry) {
  if (!entry) return;
  pushBridgeEvent({ type: "networkCapture", tabId, entry });
}

export function shouldCaptureNetworkCandidate(url, method, rType) {
  if (!url || !url.startsWith("http")) return false;
  if (method === "OPTIONS") return false;
  if (rType && rType !== "Fetch" && rType !== "XHR" && rType !== "Document") return false;
  if (CAPTURE_STATIC_EXT_RE.test(url)) return false;
  return true;
}

export async function finalizeCapturedNetworkRequest(tabId, reqKey) {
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
    } catch (_) {
      responseBody = null;
    }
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

export async function handleBgFetch(params = {}) {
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
  const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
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
            try { await reader.cancel(); } catch (err) { console.warn("[fmu] bgFetch reader.cancel failed:", err && err.message ? err.message : err); }
            break;
          }
          chunks.push(value);
          total += value.byteLength;
        }
      } finally {
        try { reader.releaseLock(); } catch (err) { console.warn("[fmu] bgFetch reader.releaseLock failed:", err && err.message ? err.message : err); }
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
      } catch (_) {
        parsedJson = null;
      }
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

// [4.5] Single-IPC bounded concurrent batch fetch inside Chrome MV3 service worker.
export async function handleBgFetchBatch(params = {}) {
  const requests = Array.isArray(params.requests) ? params.requests : [];
  if (requests.length === 0) {
    return { ok: true, count: 0, ms: 0, results: [] };
  }
  const capped = requests.slice(0, 200);
  const concurrency = Math.max(1, Math.min(6, Number(params.concurrency || 4)));
  const t0 = Date.now();
  const results = new Array(capped.length);
  let nextIdx = 0;

  async function worker() {
    while (true) {
      const idx = nextIdx++;
      if (idx >= capped.length) return;
      const item = capped[idx] || {};
      try {
        results[idx] = await handleBgFetch(item);
      } catch (err) {
        results[idx] = {
          ok: false,
          status: 0,
          url: String(item.url || ""),
          error: String((err && err.message) || err || "bgFetch failed"),
          ms: 0
        };
      }
    }
  }

  const workers = [];
  for (let i = 0; i < Math.min(concurrency, capped.length); i++) {
    workers.push(worker());
  }
  await Promise.all(workers);
  return {
    ok: results.every(r => r && r.ok),
    count: results.length,
    ms: Date.now() - t0,
    results
  };
}
