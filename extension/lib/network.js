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

const FMU_DNR_RULE_MIN = 900001;
const FMU_DNR_RULE_MAX = 999999;
let nextDnrRuleId = FMU_DNR_RULE_MIN;

function allocateDnrRuleId() {
  const id = nextDnrRuleId++;
  if (nextDnrRuleId > FMU_DNR_RULE_MAX) nextDnrRuleId = FMU_DNR_RULE_MIN;
  return id;
}

export async function cleanupDnrSessionRules() {
  if (typeof chrome === "undefined" || !chrome.declarativeNetRequest || typeof chrome.declarativeNetRequest.getSessionRules !== "function") {
    return;
  }
  try {
    const existing = await chrome.declarativeNetRequest.getSessionRules();
    const staleIds = (existing || [])
      .map(r => r && r.id)
      .filter(id => Number.isInteger(id) && id >= FMU_DNR_RULE_MIN && id <= FMU_DNR_RULE_MAX);
    if (staleIds.length > 0) {
      await chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: staleIds });
    }
  } catch (_) {}
}

// In-memory-only MV3 cache for storage_token auth (NEVER persisted to storage, disk, logs, or returned to Python).
const storageTokenCache = new Map();
const DEFAULT_STORAGE_TOKEN_TTL_MS = 300000;
const MAX_STORAGE_TOKEN_TTL_MS = 900000;

export function clearStorageTokenCache() {
  storageTokenCache.clear();
}

function storageTokenCacheKey(authSpec, targetOrigin) {
  return [
    targetOrigin,
    String(authSpec.storage || "localStorage"),
    String(authSpec.db || ""),
    String(authSpec.store || ""),
    String(authSpec.key || ""),
    String(authSpec.json_path || authSpec.jsonPath || "")
  ].join("|");
}

// Executed in page MAIN world to read a token from web storage without exposing page internals to Python.
function _readStorageTokenInPage(spec) {
  function resolveJsonPath(raw, jsonPath) {
    let cur = raw;
    if (typeof cur === "string" && jsonPath) {
      try { cur = JSON.parse(cur); } catch (_) { return null; }
    }
    if (!jsonPath) {
      return typeof cur === "string" ? cur : (cur != null ? String(cur) : null);
    }
    const parts = String(jsonPath).split(".").filter(Boolean);
    for (const part of parts) {
      if (typeof cur === "string") {
        try { cur = JSON.parse(cur); } catch (_) { return null; }
      }
      if (cur == null || typeof cur !== "object") return null;
      cur = cur[part];
    }
    return typeof cur === "string" ? cur : (cur != null ? String(cur) : null);
  }

  const kind = String(spec.storage || "localStorage");
  const key = String(spec.key || "");
  const jsonPath = String(spec.jsonPath || "");

  if (kind === "localStorage" || kind === "sessionStorage") {
    const storeObj = kind === "sessionStorage" ? window.sessionStorage : window.localStorage;
    if (!storeObj) return { ok: false, reason: "storage_unavailable" };
    const raw = storeObj.getItem(key);
    if (raw == null) return { ok: false, reason: "key_not_found" };
    const val = resolveJsonPath(raw, jsonPath);
    if (!val) return { ok: false, reason: "path_not_found" };
    return { ok: true, value: val };
  }

  if (kind === "indexedDB") {
    let dbName = String(spec.db || "");
    let storeName = String(spec.store || "");
    let idbKey = key;
    if ((!dbName || !storeName) && key.includes("/")) {
      const segs = key.split("/");
      if (segs.length >= 3) {
        dbName = dbName || segs[0];
        storeName = storeName || segs[1];
        idbKey = segs.slice(2).join("/");
      }
    }
    if (!dbName || !storeName || !idbKey) {
      return { ok: false, reason: "invalid_indexeddb_spec" };
    }
    return new Promise(resolve => {
      try {
        const openReq = window.indexedDB.open(dbName);
        openReq.onerror = () => resolve({ ok: false, reason: "idb_open_error" });
        openReq.onsuccess = () => {
          const db = openReq.result;
          try {
            if (!db.objectStoreNames.contains(storeName)) {
              db.close();
              resolve({ ok: false, reason: "idb_store_not_found" });
              return;
            }
            const tx = db.transaction(storeName, "readonly");
            const getReq = tx.objectStore(storeName).get(idbKey);
            getReq.onerror = () => {
              db.close();
              resolve({ ok: false, reason: "idb_read_error" });
            };
            getReq.onsuccess = () => {
              db.close();
              const val = resolveJsonPath(getReq.result, jsonPath);
              if (!val) resolve({ ok: false, reason: "path_not_found" });
              else resolve({ ok: true, value: val });
            };
          } catch (_) {
            try { db.close(); } catch (_2) {}
            resolve({ ok: false, reason: "idb_tx_error" });
          }
        };
      } catch (_) {
        resolve({ ok: false, reason: "idb_unavailable" });
      }
    });
  }

  return { ok: false, reason: "unsupported_storage_kind" };
}

async function waitForTabReady(tabId, timeoutMs = 6000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const t = await chrome.tabs.get(tabId);
      if (t && t.status === "complete") return true;
    } catch (_) {
      return false;
    }
    await new Promise(r => setTimeout(r, 120));
  }
  return false;
}

async function resolveStorageToken(authSpec, fallbackOrigin, forceRefresh = false) {
  if (!authSpec || typeof authSpec !== "object") {
    return { ok: false, reason: "missing_storage_auth_spec" };
  }
  let targetOrigin = fallbackOrigin;
  if (authSpec.origin) {
    try {
      targetOrigin = new URL(String(authSpec.origin)).origin;
    } catch (_) {
      return { ok: false, reason: "invalid_storage_origin" };
    }
  }
  const cacheKey = storageTokenCacheKey(authSpec, targetOrigin);
  const ttlMs = Math.max(5000, Math.min(MAX_STORAGE_TOKEN_TTL_MS, Number(authSpec.ttl_ms || authSpec.ttlMs || DEFAULT_STORAGE_TOKEN_TTL_MS)));
  if (!forceRefresh) {
    const hit = storageTokenCache.get(cacheKey);
    if (hit && hit.expiresAt > Date.now() && hit.token) {
      return { ok: true, token: hit.token, cached: true };
    }
  }
  storageTokenCache.delete(cacheKey);

  if (typeof chrome === "undefined" || !chrome.tabs || !chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return { ok: false, reason: "chrome_scripting_unavailable" };
  }

  let tabId = null;
  let createdTempTab = false;
  try {
    const tabs = (typeof chrome.tabs.query === "function") ? ((await chrome.tabs.query({})) || []) : [];
    const matching = tabs.find(t => {
      if (!t || !t.id || t.discarded || !t.url || !/^https?:\/\//i.test(t.url)) return false;
      try { return new URL(t.url).origin === targetOrigin; } catch (_) { return false; }
    });
    if (matching) {
      tabId = matching.id;
    } else if (authSpec.openHiddenTab !== false && typeof chrome.tabs.create === "function") {
      const created = await chrome.tabs.create({ url: targetOrigin, active: false });
      tabId = created && created.id ? created.id : null;
      createdTempTab = tabId !== null;
      if (tabId !== null) {
        await waitForTabReady(tabId, 6000);
      }
    }
    if (tabId === null) {
      return { ok: false, reason: "no_origin_tab" };
    }
    const execSpec = {
      storage: String(authSpec.storage || "localStorage"),
      key: String(authSpec.key || ""),
      jsonPath: String(authSpec.json_path || authSpec.jsonPath || ""),
      db: String(authSpec.db || ""),
      store: String(authSpec.store || "")
    };
    const results = await chrome.scripting.executeScript({
      target: { tabId, frameIds: [0] },
      world: "MAIN",
      func: _readStorageTokenInPage,
      args: [execSpec]
    });
    const res = results && results[0] && results[0].result;
    if (!res || !res.ok || !res.value) {
      return { ok: false, reason: (res && res.reason) || "token_not_found" };
    }
    const token = String(res.value);
    storageTokenCache.set(cacheKey, { token, expiresAt: Date.now() + ttlMs });
    return { ok: true, token, cached: false };
  } catch (_) {
    return { ok: false, reason: "storage_read_failed" };
  } finally {
    if (createdTempTab && tabId !== null && chrome.tabs && typeof chrome.tabs.remove === "function") {
      try { await chrome.tabs.remove(tabId); } catch (_) {}
    }
  }
}

const GQL_AUTH_CODE_RE = /\b(UNAUTHENTICATED|FORBIDDEN|UNAUTHORIZED|AUTH_REQUIRED|NOT_AUTHENTICATED|ACCESS_DENIED|SESSION_EXPIRED|INVALID_TOKEN|LOGIN_REQUIRED)\b/i;
const GQL_AUTH_MSG_RE = /(unauthenticated|unauthorized|not logged in|login required|please log in|please sign in|authentication required|session expired|invalid token|access denied|forbidden)/i;

function isAnonymousViewerId(val) {
  if (typeof val !== "string" || !val) return false;
  const trimmed = val.trim();
  if (/^(?:viewer:)?anon(?:ymous)?$/i.test(trimmed) || /:anon(?:ymous)?$/i.test(trimmed)) return true;
  if (/^[A-Za-z0-9+/=]{8,64}$/.test(trimmed)) {
    try {
      const decoded = atob(trimmed);
      if (/:anon(?:ymous)?$/i.test(decoded) || /^anon(?:ymous)?$/i.test(decoded)) return true;
    } catch (_) {}
  }
  return false;
}

export function detectGraphqlSoftAuthError(parsedJson) {
  if (!parsedJson || typeof parsedJson !== "object" || Array.isArray(parsedJson)) return null;
  const errs = Array.isArray(parsedJson.errors) ? parsedJson.errors : [];
  if (errs.length === 0) return null;
  for (const e of errs) {
    if (!e || typeof e !== "object") {
      const s = String(e || "");
      if (GQL_AUTH_MSG_RE.test(s)) return `GraphQL auth error: ${s.slice(0, 100)}`;
      continue;
    }
    const ext = (e.extensions && typeof e.extensions === "object") ? e.extensions : {};
    const codeStr = [e.code, ext.code, ext.classification, ext.errorType, e.type].filter(Boolean).join(" ");
    if (codeStr && GQL_AUTH_CODE_RE.test(codeStr)) {
      const msg = String(e.message || codeStr).slice(0, 100);
      return `GraphQL auth error (${codeStr.trim()}): ${msg}`;
    }
    const msg = String(e.message || "");
    if (msg && GQL_AUTH_MSG_RE.test(msg)) {
      return `GraphQL auth error: ${msg.slice(0, 100)}`;
    }
  }
  const data = parsedJson.data;
  if (data && typeof data === "object") {
    const viewer = data.viewer || data.me || data.currentUser;
    if (viewer && typeof viewer === "object" && isAnonymousViewerId(viewer.id)) {
      const firstMsg = String((errs[0] && errs[0].message) || "anonymous viewer").slice(0, 100);
      return `GraphQL auth error (anonymous viewer): ${firstMsg}`;
    }
  }
  return null;
}

async function installSameOriginDnrRule(rawUrl, targetUrl, method, desiredOrigin, desiredReferer) {
  if (typeof chrome === "undefined" || !chrome.declarativeNetRequest || typeof chrome.declarativeNetRequest.updateSessionRules !== "function") {
    return null;
  }
  const ruleId = allocateDnrRuleId();
  const requestHeaders = [
    { header: "Origin", operation: "set", value: desiredOrigin },
    { header: "Referer", operation: "set", value: desiredReferer }
  ];
  const condition = {
    requestDomains: [targetUrl.hostname],
    tabIds: [-1],
    resourceTypes: ["xmlhttprequest", "other"]
  };
  const basePath = `${targetUrl.origin}${targetUrl.pathname}`;
  if (!/[*|^]/.test(basePath)) {
    condition.urlFilter = `|${basePath}`;
  }
  const rule = {
    id: ruleId,
    priority: 1,
    action: {
      type: "modifyHeaders",
      requestHeaders
    },
    condition
  };
  try {
    await chrome.declarativeNetRequest.updateSessionRules({
      removeRuleIds: [ruleId],
      addRules: [rule]
    });
    return ruleId;
  } catch (_) {
    return null;
  }
}

export async function handleBgFetch(params = {}) {
  const rawUrl = String(params.url || "").trim();
  if (!rawUrl || !/^https?:\/\//i.test(rawUrl)) {
    throw new Error("bgFetch requires an http:// or https:// URL");
  }
  const targetUrl = new URL(rawUrl);
  const method = String(params.method || "GET").toUpperCase();
  const maxBytes = Math.max(4096, Math.min(8 * 1024 * 1024, Number(params.maxBytes || 1048576)));
  const timeoutMs = Math.max(500, Math.min(60000, Number(params.timeoutMs || 15000)));
  const credentials = params.credentials === "omit" ? "omit" : "include";
  const headers = {};
  let explicitOrigin = "";
  let explicitReferer = "";
  if (params.headers && typeof params.headers === "object") {
    for (const [k, v] of Object.entries(params.headers)) {
      if (v === undefined || v === null) continue;
      const kl = String(k).toLowerCase();
      if (kl === "origin") {
        explicitOrigin = String(v);
        continue;
      }
      if (kl === "referer") {
        explicitReferer = String(v);
        continue;
      }
      headers[String(k)] = String(v);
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

  const storageAuth = (params.storageAuth && typeof params.storageAuth === "object")
    ? params.storageAuth
    : (params.auth && typeof params.auth === "object" && params.auth.kind === "storage_token" ? params.auth : null);

  async function executeFetchOnce(forceTokenRefresh) {
    const reqHeaders = { ...headers };
    let usedCachedToken = false;
    if (storageAuth) {
      const tokRes = await resolveStorageToken(storageAuth, targetUrl.origin, forceTokenRefresh);
      if (!tokRes.ok || !tokRes.token) {
        return {
          ok: false,
          status: 401,
          url: rawUrl,
          contentType: "",
          headers: {},
          body: null,
          rawBytes: 0,
          json: null,
          truncated: false,
          authRequired: true,
          error: `storage_token resolution failed (${tokRes.reason || "not_found"}) for ${storageAuth.origin || targetUrl.origin}`,
          ms: 0
        };
      }
      usedCachedToken = Boolean(tokRes.cached);
      const headerName = String(storageAuth.header || "Authorization");
      const prefix = storageAuth.prefix !== undefined ? String(storageAuth.prefix) : "Bearer ";
      const rawToken = tokRes.token;
      reqHeaders[headerName] = (prefix && !rawToken.startsWith(prefix)) ? `${prefix}${rawToken}` : rawToken;
    }

    const needSameOriginDnr = (
      params.sameOrigin !== false
      && (method !== "GET" && method !== "HEAD" || Boolean(explicitOrigin) || Boolean(explicitReferer))
    );
    let dnrRuleId = null;
    const t0 = Date.now();
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
    try {
      if (needSameOriginDnr) {
        const desiredOrigin = explicitOrigin || targetUrl.origin;
        const desiredReferer = explicitReferer || `${desiredOrigin}/`;
        dnrRuleId = await installSameOriginDnrRule(rawUrl, targetUrl, method, desiredOrigin, desiredReferer);
      }
      const resp = await fetch(rawUrl, {
        method,
        headers: reqHeaders,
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
          if (kl !== "set-cookie" && kl !== "authorization") respHeaders[kl] = String(v).slice(0, 300);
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
      const gqlAuthErr = detectGraphqlSoftAuthError(parsedJson);
      const omitDupBody = parsedJson !== null && !params.includeBody;
      const result = {
        ok: Boolean(resp.ok) && !gqlAuthErr,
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
      if (gqlAuthErr) {
        result.authRequired = true;
        result.softAuthError = gqlAuthErr;
        result.error = gqlAuthErr;
      }
      return { result, usedCachedToken };
    } finally {
      if (timer) clearTimeout(timer);
      if (dnrRuleId !== null && typeof chrome !== "undefined" && chrome.declarativeNetRequest && typeof chrome.declarativeNetRequest.updateSessionRules === "function") {
        try {
          await chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: [dnrRuleId] });
        } catch (_) {}
      }
    }
  }

  const first = await executeFetchOnce(false);
  if (!first.result) return first;
  if (storageAuth && first.usedCachedToken && (first.result.status === 401 || first.result.status === 403 || first.result.authRequired)) {
    const retried = await executeFetchOnce(true);
    return retried.result || retried;
  }
  return first.result;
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
