// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

export const DEFAULT_RELAY_URL = "ws://127.0.0.1:19222/ext";
export const sessionGroups = new Map();
export const ensureAgentGroupChains = new Map();
export const sessionTabs = new Map();
// A recycle reply may be lost after we sent it. These implicit aliases
// belong to the agent slot only, never to a subsequent human occupant.
export const recycledAliases = new Map();
export const attachedDebuggers = new Set();
export const debuggerLastUsedAt = new Map();
export const verifiedRendererTabs = new Map();
export const IDLE_DEBUGGER_DETACH_MS = 5 * 60 * 1000;
export const initializedRuntimeTabs = new Map();
export const STRICT_CSP_HOSTS_KEY = "fmuStrictCspHosts";
export const strictCspHosts = new Set();
export const attachingDebuggers = new Map();
export const pendingNetRequests = new Map();
export const capturingNetworkTabs = new Map();
export const cdpEventTabs = new Set();
export const capturePendingRequests = new Map();
export const recentJsonHintUrls = new Map();
export const CAPTURE_STATIC_EXT_RE = /\.(?:js|mjs|cjs|css|map|png|jpe?g|gif|webp|svg|ico|bmp|avif|woff2?|ttf|eot|otf|mp4|webm|m4s|m3u8|mp3|ogg|wav|pdf|zip|wasm)(?:[?#]|$)/i;
export const tabNavGenerations = new Map();
export const removedTabIds = new Set();


export const AGENT_TAB_CLAIMS_KEY = "fmuAgentTabClaims";
export const AGENT_GROUP_TITLES_KEY = "fmuAgentGroupTitles";
export const AGENT_GROUP_TITLE_RE = /^(?:(?:🤖\s*)?Agent(?:$|\s)|(?:Devin|Codex|Claude|Antigravity|Gemini|Cursor|DeepSeek|OpenCode|Goose|Amp)(?:$|\s+\d+$| · ))/;
export const agentTabClaims = new Map();
export const agentGroupTitles = new Set();
export const lastActiveTabByWindow = new Map();
export const agentActionRestoreTab = new Map();
export const fmuRestoringTabIds = new Set();
export const fmuSuppressTouchUntil = new Map();
export const fileChooserInterceptSeq = new Map();
export const fmuGroupingUntil = new Map();
export const pendingGroupChecks = new Map();
export const inFlightRpcCounts = new Map();
export const lastClaimTouchSavedAt = new Map();
export const CLAIM_TOUCH_SAVE_INTERVAL_MS = 30000;
export const DEFAULT_CLEANUP_POLICY = {
  mode: "safe-reap",
  blankIdleSec: 180,
  parkIdleSec: 1200,
  reapIdleSec: 1800,
  handoffCollapseIdleSec: 1800,
  maxIdleAgentTabs: 12,
  keepTtlSec: 2700
};
export const swStartedAt = Date.now();
export const BLANK_OR_ERROR_URL_RE = /^(?:$|about:blank|chrome:\/\/newtab\/?|chrome-error:\/\/|edge:\/\/newtab\/?)/i;
export const PROTECTED_AUTH_URL_RE = /(?:^https?:\/\/(?:passwords\.google\.com|accounts\.google\.com|id\.[^/]+|identity\.[^/]+|auth\.[^/]+|login\.[^/]+|signin\.[^/]+|sso\.[^/]+)\/|(?:\/|[?&#])(?:log[-_]?in|sign[-_]?in|oauth2?|authorize|sso|2fa|mfa|otp|challenge|captcha|verify|password|reset[-_]?password|forgot[-_]?password|change[-_]?password|checkout|pay(?:ment|wall)?|billing|cart|register|enroll|newlogin)(?:[/?#=&_-]|$))/i;
export const PROTECTED_AUTH_TITLE_RE = /(?:\b(?:log\s*in|sign\s*in|two[- ]factor|2fa|verification\s+code|reset\s+password|forgot(?:\s+your)?\s+password|change\s+password|password\s+manager|checkout|payment|captcha|verify\s+you\s+are\s+human|security\s+check)\b|登录|登入|安全验证|找回密码|重置密码|修改密码|结算|支付)/i;
export const PROTECTED_WORK_HOST_RE = /(?:^|\.)(?:colab\.research\.google\.com|vscode\.dev|github\.dev|codespaces\.new|figma\.com|docs\.google\.com|sheets\.google\.com|slides\.google\.com|notion\.so|overleaf\.com|replit\.com|codesandbox\.io|stackblitz\.com)$/i;
export const PROTECTED_WORK_PATH_RE = /(?:\/notebooks\/|\/lab\/tree\/|^\/code\/)/i;

export const AGENT_DOWNLOAD_HOLD_MS = 12000;
export const AGENT_DOWNLOAD_POST_COMPLETE_MS = 1500;
export const AGENT_DOWNLOAD_MAX_BYTES = 50 * 1024 * 1024;
export const AGENT_DOWNLOAD_INLINE_MAX_BYTES = 4 * 1024 * 1024;
export const AGENT_DOWNLOAD_CHUNK_BYTES = 3 * 1024 * 1024;
export const AGENT_DOWNLOAD_STREAM_MAX_BYTES = 2 * 1024 * 1024 * 1024;
export const AGENT_NETWORK_URL_TTL_MS = 60000;
export const AGENT_BLOB_URL_TTL_MS = 15 * 60 * 1000;
export const AGENT_FRAME_URL_TTL_MS = 15 * 60 * 1000;
export const RECENT_CLOSED_AGENT_URL_TTL_MS = 30000;
export const agentTabUrls = new Map();
export const agentTabFrameUrls = new Map();
export const recentClosedAgentUrls = new Map();
export const recentAgentNetworkUrls = new Map();
export const recentAgentBlobUrls = new Map();
export const tabExecutionContexts = new Map();
export const tabChildSessions = new Map();
export const recentTabPostUrls = new Map();
export const activeAgentDownloadIds = new Set();
export const erasedAgentDownloadIds = new Set();
export const fetchEnabledTabs = new Set();
export const closingTabIds = new Set();
export const navigatingTabIds = new Set();
// Active only while dispatching an inline or continued recycle RPC.
export const recycleChecks = new Map();
// Remember activation separately from creation while a tab has no opened claim.
// Creation invalidates older ledger proof, but isn't itself a user touch.
export const recentlyActivatedTabIds = new Map();
export const pendingBridgeAcks = new Map();

export const extState = {
  relayUrl: DEFAULT_RELAY_URL,
  ws: null,
  isConnecting: false,
  reconnectTimer: null,
  strictCspHostsLoaded: null,
  cachedRuntimeJs: "",
  cachedRuntimeVersion: "",
  activeScreencastTabId: null,
  desiredScreencastTabId: null,
  screencastGeneration: 0,
  screencastTransitionChain: Promise.resolve(),
  screencastIdleTimer: null,
  lastScreencastPushAt: 0,
  lastPreviewPushByTab: new Map(),
  pendingPreviewTimer: null,
  pendingPreviewTabId: null,
  inFlightPreviewTabId: null,
  previewGeneration: 0,
  navGenSeq: 0,
  agentTabClaimsLoaded: null,
  lastCleanupPolicy: { ...DEFAULT_CLEANUP_POLICY },
  lastOwnerActivityMs: new Map(),
  lastAutoSweepAt: 0,
  activeSweepPromise: null,
  bridgeAckSeq: 0,
  inFlightAgentDownloadActions: 0,
  downloadUiSuppressed: false,
  downloadUiHoldUntil: 0,
  downloadUiRestoreTimer: null,
  agentTabUrlsHydrated: false,
  promptForDownload: false,
};

export const BLOB_REVOKE_DEFER_SCRIPT = `(() => {
  try {
    if (window.__fmuBlobRevokeHooked) return;
    window.__fmuBlobRevokeHooked = true;
    if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
      const origCreate = URL.createObjectURL.bind(URL);
      URL.createObjectURL = function(obj) {
        const u = origCreate(obj);
        try {
          if (typeof u === "string" && u.startsWith("blob:")) {
            if (obj && typeof obj.size === "number" && typeof obj.slice === "function") {
              const created = (window.__fmuCreatedBlobs = window.__fmuCreatedBlobs || new Map());
              if (created.size >= 16) {
                const oldest = created.keys().next().value;
                if (oldest !== undefined) created.delete(oldest);
              }
              created.set(u, obj);
            }
            if (typeof window.__fmuBlobCreated === "function") {
              window.__fmuBlobCreated(u);
            }
          }
        } catch (_) {}
        return u;
      };
    }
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
          if (window.__fmuCreatedBlobs) window.__fmuCreatedBlobs.delete(u);
          try { orig(u); } catch (_) {}
        }, 15000);
        pendingRevokes.set(u, { orig, timer });
      };
      window.__fmuReleaseBlob = function(u) {
        try {
          if (window.__fmuBlobCache) window.__fmuBlobCache.delete(u);
          if (window.__fmuCreatedBlobs) window.__fmuCreatedBlobs.delete(u);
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

// [3.5] Zero-overhead single-injection stealth anti-detection patch.
// Guards against double-injection via a non-enumerable property on EventTarget.prototype
// (invisible to window key scans) and ensures navigator.webdriver === false (not undefined).
export const STEALTH_PATCH_JS = `(() => {
  try {
    if (EventTarget.prototype.__lsn) return;
    Object.defineProperty(EventTarget.prototype, "__lsn", {
      value: 1,
      enumerable: false,
      configurable: false,
      writable: false
    });
    const navProto = Object.getPrototypeOf(navigator);
    if (navProto) {
      Object.defineProperty(navProto, "webdriver", {
        get: () => false,
        configurable: true,
        enumerable: true
      });
    }
    if (typeof window.chrome === "undefined") {
      Object.defineProperty(window, "chrome", {
        value: { runtime: {}, app: { isInstalled: false } },
        configurable: true,
        enumerable: true
      });
    } else if (window.chrome && typeof window.chrome.runtime === "undefined") {
      window.chrome.runtime = {};
    }
    if (Array.isArray(navigator.languages) && navigator.languages.length === 0) {
      Object.defineProperty(navProto, "languages", {
        get: () => ["en-US", "en"],
        configurable: true
      });
    }
    if (navigator.permissions && typeof navigator.permissions.query === "function") {
      const origQuery = navigator.permissions.query.bind(navigator.permissions);
      navigator.permissions.query = (params) => {
        if (params && params.name === "notifications" && typeof Notification !== "undefined") {
          return Promise.resolve({ state: Notification.permission });
        }
        return origQuery(params);
      };
    }
  } catch (_) {}
})();`;

export function currentTabNavGeneration(tabId) {
  let gen = tabNavGenerations.get(tabId);
  if (!gen) {
    gen = ++extState.navGenSeq;
    tabNavGenerations.set(tabId, gen);
  }
  return gen;
}

export function bumpTabNavGeneration(tabId) {
  const next = ++extState.navGenSeq;
  tabNavGenerations.set(tabId, next);
  return next;
}

export function clearTabNavGeneration(tabId) {
  tabNavGenerations.delete(tabId);
}

export function isAgentDownloadWindowActive() {
  return extState.inFlightAgentDownloadActions > 0 || activeAgentDownloadIds.size > 0 || Date.now() < extState.downloadUiHoldUntil;
}

export function claimStorage() {
  return (chrome.storage && chrome.storage.session) || null;
}

export function persistentStorage() {
  return (chrome.storage && (chrome.storage.local || chrome.storage.session)) || null;
}

export function pushBridgeEvent(payload) {
  if (!extState.ws || extState.ws.readyState !== WebSocket.OPEN || !payload) return;
  try {
    extState.ws.send(JSON.stringify(payload));
  } catch (err) {
    console.warn("[fmu] bridge send failed:", err && err.message ? err.message : err);
  }
}

export function markFmuGroupingTabs(tabIds, target = -1) {
  // A newly allocated group has no ID until tabs.group resolves. Its own
  // event can arrive before that, while the group still has no title.
  const change = { target, until: Date.now() + 500 };
  if (target instanceof Promise) {
    change.until = Infinity;
    target.then(id => {
      change.target = id;
      change.until = Date.now() + 500;
    }, () => { change.until = 0; });
  }
  for (const tid of Array.isArray(tabIds) ? tabIds : [tabIds]) {
    if (tid !== undefined && tid !== null) {
      fmuGroupingUntil.set(Number(tid), change);
    }
  }
}

export function fmuGroupingTarget(tabId) {
  const change = fmuGroupingUntil.get(tabId);
  fmuGroupingUntil.delete(tabId);
  if (change && change.until > Date.now()) return change.target;
}

export function isTabInFlight(tabId) {
  const n = Number(tabId);
  return (
    (inFlightRpcCounts.get(n) || 0) > 0
    || n === extState.activeScreencastTabId
    || capturingNetworkTabs.has(n)
    || cdpEventTabs.has(n)
    || navigatingTabIds.has(n)
    || closingTabIds.has(n)
  );
}

export function getHostname(rawUrl) {
  try {
    const u = new URL(normalizeNavUrl(rawUrl));
    return (u.hostname || "").toLowerCase();
  } catch (_) {
    return "";
  }
}

export function hasUrlScheme(rawUrl) {
  return /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(String(rawUrl || "").trim());
}

export function normalizeNavUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s || s === "about:blank") return s || "about:blank";
  return hasUrlScheme(s) ? s : `https://${s}`;
}

export function isDebuggableTabUrl(rawUrl) {
  const u = String(rawUrl || "").trim().toLowerCase();
  if (!u || u === "about:blank") return false;
  return !u.startsWith("chrome://") && !u.startsWith("devtools://") && !u.startsWith("chrome-extension://");
}

export function isNavigationError(err) {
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

export function withTimeout(promise, ms, message) {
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

export function isDiscardedTab(t) {
  return !t || t.discarded === true || t.status === "unloaded";
}

export function formatExtensionInfo(ext) {
  return {
    id: String((ext && ext.id) || ""),
    name: String((ext && ext.name) || ""),
    enabled: Boolean(ext && ext.enabled),
    type: String((ext && ext.type) || ""),
    version: String((ext && ext.version) || "")
  };
}
