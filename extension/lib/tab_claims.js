// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import {
  sessionGroups,
  tabNavGenerations,
  ensureAgentGroupChains,
  sessionTabs,
  recycledAliases,
  attachedDebuggers,
  debuggerLastUsedAt,
  verifiedRendererTabs,
  initializedRuntimeTabs,
  removedTabIds,
  AGENT_TAB_CLAIMS_KEY,
  AGENT_GROUP_TITLES_KEY,
  AGENT_GROUP_TITLE_RE,
  agentTabClaims,
  agentGroupTitles,
  lastClaimTouchSavedAt,
  CLAIM_TOUCH_SAVE_INTERVAL_MS,
  DEFAULT_CLEANUP_POLICY,
  BLANK_OR_ERROR_URL_RE,
  PROTECTED_AUTH_URL_RE,
  PROTECTED_AUTH_TITLE_RE,
  PROTECTED_WORK_HOST_RE,
  PROTECTED_WORK_PATH_RE,
  agentTabUrls,
  activeAgentDownloadIds,
  closingTabIds,
  recentlyActivatedTabIds,
  extState,
  claimStorage,
  persistentStorage,
  pushBridgeEvent,
  markFmuGroupingTabs,
  fmuGroupingUntil,
  pendingGroupChecks,
  isTabInFlight,
  isDebuggableTabUrl,
  withTimeout,
  isDiscardedTab
} from "./state.js";
import { waitForTabRemoved, ensureDebuggerAndFocusEmulation } from "./debugger.js";
import { stopLiveScreencast } from "./screencast.js";

export function normalizeClaimRecord(raw, now = Date.now()) {
  const base = raw && typeof raw === "object" ? raw : {};
  // Older unmute handlers could mark an anonymous human tab as opened.
  const proven = base.explicitOpen || base.owner || base.agent || base.parentTabId;
  return {
    owner: String(base.owner || ""),
    opened: Boolean(base.opened && proven),
    explicitOpen: Boolean(base.explicitOpen),
    agent: String(base.agent || ""),
    createdAt: Number(base.createdAt) > 0 ? Number(base.createdAt) : now,
    lastUsedAt: Number(base.lastUsedAt) > 0 ? Number(base.lastUsedAt) : (Number(base.createdAt) > 0 ? Number(base.createdAt) : now),
    userTouched: Boolean(base.userTouched),
    touchKind: String(base.touchKind || (base.userTouched ? "human" : "")),
    userTouchedAt: Number(base.userTouchedAt || 0),
    keep: Boolean(base.keep),
    keepReason: String(base.keepReason || ""),
    keepExpiresAt: Number(base.keepExpiresAt) > 0 ? Number(base.keepExpiresAt) : 0,
    ephemeral: Boolean(base.ephemeral),
    allowAudio: Boolean(base.allowAudio),
    autoMuted: Boolean(base.autoMuted),
    parkedAt: Number(base.parkedAt) > 0 ? Number(base.parkedAt) : 0,
    parentTabId: Number(base.parentTabId) > 0 ? Number(base.parentTabId) : 0
  };
}

export function loadAgentTabClaims() {
  if (!extState.agentTabClaimsLoaded) {
    const cStore = claimStorage();
    const pStore = persistentStorage();
    extState.agentTabClaimsLoaded = Promise.all([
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
  return extState.agentTabClaimsLoaded;
}

export function saveAgentTabClaims() {
  const store = claimStorage();
  return store ? store.set({ [AGENT_TAB_CLAIMS_KEY]: Object.fromEntries(agentTabClaims) }) : Promise.resolve();
}

// Both onReplaced and the result of tabs.discard can describe the same change.
// Moving the original claim object once keeps existing takeover and keep evidence.
export async function migrateTabId(oldTabId, newTabId) {
  await loadAgentTabClaims();
  if (oldTabId === newTabId || !agentTabClaims.has(oldTabId) || agentTabClaims.has(newTabId)) return;
  const move = pendingGroupChecks.get(oldTabId);
  if (move) move.tabId = newTabId;
  for (const map of [agentTabClaims, recycledAliases, agentTabUrls, lastClaimTouchSavedAt,
                     recentlyActivatedTabIds, pendingGroupChecks]) {
    if (!map.has(oldTabId)) continue;
    map.set(newTabId, map.get(oldTabId));
    map.delete(oldTabId);
  }
  for (const [sid, tid] of sessionTabs) {
    if (tid === oldTabId) sessionTabs.set(sid, newTabId);
  }
  removedTabIds.delete(newTabId);
  attachedDebuggers.delete(oldTabId);
  debuggerLastUsedAt.delete(oldTabId);
  verifiedRendererTabs.delete(oldTabId);
  initializedRuntimeTabs.delete(oldTabId);
  pushBridgeEvent({ type: "tabReplaced", oldTabId, newTabId });
  await saveAgentTabClaims();
}

export function saveAgentGroupTitles() {
  const store = persistentStorage();
  return store ? store.set({ [AGENT_GROUP_TITLES_KEY]: Array.from(agentGroupTitles) }) : Promise.resolve();
}

export function isAgentGroupTitle(rawTitle) {
  const title = String(rawTitle || "").trim();
  if (!title) return false;
  return AGENT_GROUP_TITLE_RE.test(title) || agentGroupTitles.has(title);
}

export async function rememberAgentGroupTitle(rawTitle) {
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

export async function isAgentGroupId(groupId) {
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

export function keepExpiryFor(reason, ttlSec = undefined, now = Date.now()) {
  const explicit = ttlSec !== undefined && ttlSec !== null && Number.isFinite(Number(ttlSec));
  if (!explicit && !String(reason || "").startsWith("captcha_handoff:")) return 0;
  const ttl = explicit ? Number(ttlSec) : Number(mergeCleanupPolicy().keepTtlSec);
  return ttl > 0 ? now + ttl * 1000 : 0;
}

export function isKeepExpired(claim, now = Date.now()) {
  return Boolean(claim && claim.keep && Number(claim.keepExpiresAt) > 0 && now >= Number(claim.keepExpiresAt));
}

export function isKeepHeld(claim, now = Date.now()) {
  return Boolean(claim && claim.keep && !isKeepExpired(claim, now));
}

export function releaseClaimKeep(claim) {
  claim.keep = false;
  claim.keepReason = "";
  // Retain the handoff deadline through the sweep that expires the keep.
  if (claim.touchKind !== "captcha-handoff") claim.keepExpiresAt = 0;
}

export function markUserTouch(claim, reason, now = Date.now()) {
  // A pin, regroup or ordinary activation permanently supersedes a handoff.
  if (claim.userTouched && claim.touchKind !== "captcha-handoff") return false;
  const handoff = reason === "activated" && isKeepHeld(claim, now)
    && claim.keepExpiresAt > now && claim.keepReason.startsWith("captcha_handoff:");
  claim.userTouched = true;
  claim.touchKind = handoff ? "captcha-handoff" : "human";
  claim.userTouchedAt = now;
  claim.parkedAt = 0;
  return true;
}

export async function claimTab(tabId, owner, opened, agent = "", meta = null, requireCurrent = null) {
  await loadAgentTabClaims();
  requireCurrent?.();
  const now = Date.now();
  const prev = opened ? undefined : agentTabClaims.get(tabId);
  const m = meta && typeof meta === "object" ? meta : {};
  const nextKeep = m.keep !== undefined ? Boolean(m.keep) : Boolean(prev && prev.keep);
  const nextKeepReason = m.keepReason !== undefined
    ? String(m.keepReason || "")
    : (nextKeep ? String((prev && prev.keepReason) || "") : "");
  const nextKeepExpiresAt = !nextKeep
    ? (prev && prev.touchKind === "captcha-handoff" ? prev.keepExpiresAt : 0)
    : (m.keep !== undefined || m.keepTtlSec !== undefined
      ? keepExpiryFor(nextKeepReason, m.keepTtlSec, now)
      : Number((prev && prev.keepExpiresAt) || 0));
  const nextEphemeral = m.ephemeral !== undefined ? Boolean(m.ephemeral) : Boolean(prev && prev.ephemeral);
  const nextAllowAudio = m.allowAudio !== undefined ? Boolean(m.allowAudio) : Boolean(prev && prev.allowAudio);
  const nextAutoMuted = m.autoMuted !== undefined ? Boolean(m.autoMuted) : Boolean(prev && prev.autoMuted);
  const nextUserTouched = Boolean((prev && prev.userTouched)
    || (m.userTouched !== undefined ? m.userTouched : recentlyActivatedTabIds.get(Number(tabId))?.activated));
  if (opened) {
    recentlyActivatedTabIds.delete(Number(tabId));
    fmuGroupingUntil.delete(tabId);
    pendingGroupChecks.delete(tabId);
  }
  const nextParentTabId = Number(m.parentTabId) > 0 ? Number(m.parentTabId) : Number((prev && prev.parentTabId) || 0);
  const claim = {
    owner: owner || (prev ? prev.owner : ""),
    opened: Boolean(opened || (prev && prev.opened)),
    explicitOpen: Boolean(opened || prev?.explicitOpen),
    agent: agent || (prev && prev.agent) || "",
    createdAt: (prev && Number(prev.createdAt) > 0) ? Number(prev.createdAt) : now,
    lastUsedAt: now,
    userTouched: nextUserTouched,
    touchKind: nextUserTouched ? ((prev && prev.touchKind) || "human") : "",
    userTouchedAt: nextUserTouched ? ((prev && prev.userTouchedAt) || now) : 0,
    keep: nextKeep,
    keepReason: nextKeepReason,
    keepExpiresAt: nextKeepExpiresAt,
    ephemeral: nextEphemeral,
    allowAudio: nextAllowAudio,
    autoMuted: nextAutoMuted,
    parkedAt: 0,
    parentTabId: nextParentTabId
  };
  agentTabClaims.set(tabId, claim);
  lastClaimTouchSavedAt.set(Number(tabId), now);
  await saveAgentTabClaims();
  return claim;
}

export function touchAgentTab(tabId, now = Date.now()) {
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

export async function bindSessionTab(sessionId, tabId, owner, prevGroupId = undefined, agent = "", meta = null) {
  // Binding never grants `opened`: only an existing FMU claim (or a ledger restore) proves FMU opened the tab,
  // so a human tab dragged into an agent group stays a human tab.
  recycledAliases.get(sessionTabs.get(sessionId))?.delete(sessionId);
  recycledAliases.get(tabId)?.delete(sessionId);
  sessionTabs.set(sessionId, tabId);
  await claimTab(tabId, owner, false, agent, meta);
}

export async function foreignTabIds(owner) {
  if (!owner) return new Set();
  await loadAgentTabClaims();
  return new Set([...agentTabClaims].filter(([, c]) => c.owner && c.owner !== owner).map(([tabId]) => tabId));
}

export async function releaseTabClaims(tabIds, expected = null) {
  await loadAgentTabClaims();
  let changed = false;
  for (const tabId of tabIds) {
    if (expected && (agentTabClaims.get(tabId) !== expected.get(tabId) || pendingGroupChecks.has(tabId))) continue;
    agentTabUrls.delete(Number(tabId));
    lastClaimTouchSavedAt.delete(Number(tabId));
    changed = agentTabClaims.delete(tabId) || changed;
  }
  if (changed) await saveAgentTabClaims();
}

export async function maybeAutoMuteTab(tabId, tabObj = null) {
  const tid = Number(tabId);
  if (!Number.isFinite(tid) || tid <= 0 || removedTabIds.has(tid) || closingTabIds.has(tid)) {
    return false;
  }
  if (!chrome.tabs || typeof chrome.tabs.update !== "function") {
    return false;
  }
  let tab = tabObj;
  if (!tab && typeof chrome.tabs.get === "function") {
    try { tab = await chrome.tabs.get(tid); } catch (_) { return false; }
  }
  if (!tab || !tab.audible) return false;
  if (tab.mutedInfo && tab.mutedInfo.muted === true) return false;
  if (tab.active) return false;
  await loadAgentTabClaims();
  if (removedTabIds.has(tid) || closingTabIds.has(tid)) return false;
  const claim = agentTabClaims.get(tid);
  if (claim) {
    if (!claim.opened || claim.userTouched || claim.allowAudio) return false;
  } else {
    if (!(await isAgentGroupId(tab.groupId))) return false;
  }
  try {
    await chrome.tabs.update(tid, { muted: true });
    const fresh = agentTabClaims.get(tid);
    if (fresh) {
      fresh.autoMuted = true;
      void saveAgentTabClaims();
    }
    pushBridgeEvent({ type: "tabAutoMuted", tabId: tid, url: String(tab.url || tab.pendingUrl || "") });
    return true;
  } catch (_) {
    return false;
  }
}

export function mergeCleanupPolicy(override = null) {
  const src = override && typeof override === "object" ? override : {};
  const modeRaw = String(src.mode || extState.lastCleanupPolicy.mode || DEFAULT_CLEANUP_POLICY.mode).toLowerCase();
  const mode = (modeRaw === "off" || modeRaw === "park" || modeRaw === "safe-reap") ? modeRaw : DEFAULT_CLEANUP_POLICY.mode;
  const num = (key) => {
    const v = src[key] !== undefined ? Number(src[key]) : Number(extState.lastCleanupPolicy[key]);
    return Number.isFinite(v) && v >= 0 ? v : DEFAULT_CLEANUP_POLICY[key];
  };
  return {
    mode,
    blankIdleSec: num("blankIdleSec"),
    parkIdleSec: num("parkIdleSec"),
    reapIdleSec: num("reapIdleSec"),
    handoffCollapseIdleSec: num("handoffCollapseIdleSec"),
    maxIdleAgentTabs: Math.floor(num("maxIdleAgentTabs")),
    keepTtlSec: num("keepTtlSec")
  };
}

export function hasActiveDownloadForTab(tabId) {
  if (activeAgentDownloadIds.size === 0) return false;
  const n = Number(tabId);
  const tabInfo = agentTabUrls.get(n);
  return Boolean(tabInfo && extState.inFlightAgentDownloadActions > 0);
}

export function isProtectedPageUrlOrTitle(rawUrl, rawTitle) {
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
  } catch (_) {
    return "";
  }
  return "";
}

function protectedPageReason(tab) {
  return isProtectedPageUrlOrTitle(tab.url, tab.title)
    || (tab.pendingUrl && isProtectedPageUrlOrTitle(tab.pendingUrl, ""));
}

function tabActivityReason(tab) {
  if (tab.active) return "active-tab";
  if (tab.pinned) return "pinned";
  if (tab.audible) return "audible";
  return "";
}

export function classifyAgentTab(tab, claim, groupTitle, now, ownerActivityMap = extState.lastOwnerActivityMs) {
  const url = String((tab && (tab.url || tab.pendingUrl)) || "");
  if (!claim || !claim.opened) {
    return { bucket: "user", reason: "user-opened", idleSec: 0, ownerIdleSec: null };
  }
  const lastUsedAt = Number(claim.lastUsedAt || claim.createdAt || now);
  const idleSec = Math.max(0, Math.floor((now - lastUsedAt) / 1000));
  let ownerIdleSec = null;
  if (claim.owner && ownerActivityMap && ownerActivityMap.has(claim.owner)) {
    ownerIdleSec = Math.max(0, Math.floor((now - Number(ownerActivityMap.get(claim.owner) || now)) / 1000));
  }
  const activity = tabActivityReason(tab);
  if (activity) return { bucket: "C", reason: activity, idleSec, ownerIdleSec };
  if (claim.userTouched) return { bucket: "C", reason: "user-touched", idleSec, ownerIdleSec };
  if (isKeepHeld(claim, now)) {
    return {
      bucket: "C",
      reason: claim.keepReason ? `keep:${claim.keepReason}` : "keep",
      idleSec,
      ownerIdleSec
    };
  }
  if (pendingGroupChecks.has(tab.id) || isTabInFlight(tab.id)) return { bucket: "C", reason: "in-flight", idleSec, ownerIdleSec };
  if (hasActiveDownloadForTab(tab.id)) return { bucket: "C", reason: "active-download", idleSec, ownerIdleSec };
  const protectedReason = protectedPageReason(tab);
  if (protectedReason) return { bucket: "C", reason: protectedReason, idleSec, ownerIdleSec };
  if (BLANK_OR_ERROR_URL_RE.test(url)) return { bucket: "A", reason: "blank-or-error", idleSec, ownerIdleSec };
  if (claim.ephemeral) return { bucket: "A", reason: "ephemeral", idleSec, ownerIdleSec };
  return { bucket: "B", reason: "idle-agent-tab", idleSec, ownerIdleSec };
}

export async function checkTabDomSafeToClose(tabId, tabObj, opts = {}) {
  const allowProtectedPages = Boolean(opts && opts.allowProtectedPages);
  if (!tabObj) return { safe: false, reason: "missing-tab" };
  if (isDiscardedTab(tabObj)) return { safe: true, reason: "discarded" };
  if (tabObj.frozen === true) return { safe: true, reason: "frozen" };
  const url = String(tabObj.url || tabObj.pendingUrl || "");
  if (BLANK_OR_ERROR_URL_RE.test(url)) return { safe: true, reason: "blank-or-error" };
  if (!isDebuggableTabUrl(url)) return { safe: false, reason: "non-web-url" };
  if (!chrome.scripting || typeof chrome.scripting.executeScript !== "function") {
    return { safe: false, reason: "probe-failed" };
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
      if (!first.safe) return first;
      // A human can pin the page or start a sign-in while the probe runs.
      const live = await chrome.tabs.get(tabId);
      const reason = tabActivityReason(live) || (allowProtectedPages ? "" : protectedPageReason(live));
      if (reason) return { safe: false, reason };
      if (live.url !== tabObj.url || live.pendingUrl !== tabObj.pendingUrl || live.windowId !== tabObj.windowId) {
        return { safe: false, reason: "recheck-protected" };
      }
      return first;
    }
    return { safe: false, reason: "probe-empty" };
  } catch (err) {
    console.warn("[fmu] checkTabDomSafeToClose failed:", tabId, err && err.message ? err.message : err);
    return { safe: false, reason: "probe-failed" };
  }
}

export async function checkTabHasPlayingMedia(tabId, tabObj) {
  if (!tabObj || isDiscardedTab(tabObj) || tabObj.frozen === true) return false;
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

export async function getProtectedCloseReason(tabId, tabObj, claim) {
  if (pendingGroupChecks.has(tabId)) return "group-change-pending";
  const activity = tabObj && tabActivityReason(tabObj);
  if (activity) return activity;
  if (claim) {
    if (claim.userTouched) return "user-touched";
    if (isKeepHeld(claim)) return claim.keepReason ? `keep:${claim.keepReason}` : "keep";
  }
  if (tabObj && (await checkTabHasPlayingMedia(tabId, tabObj))) {
    return "playing-media";
  }
  return "";
}

// Limit concurrent Chrome operations without making a slow tab block a whole batch.
export async function mapTabs(items, fn) {
  const jobs = items.entries();
  const results = [];
  const run = async () => {
    for (const [index, item] of jobs) results[index] = await fn(item);
  };
  await Promise.all(Array.from({ length: Math.min(items.length, 6) }, run));
  return results;
}

export function skipSummary(skipped) {
  const skippedCounts = {};
  for (const { reason } of skipped) skippedCounts[reason] = (skippedCounts[reason] || 0) + 1;
  return { skipped, skippedCounts, skippedCount: skipped.length };
}

export async function sweepAgentTabsImpl(opts = {}) {
  await loadAgentTabClaims();
  if (opts.policy && typeof opts.policy === "object") {
    extState.lastCleanupPolicy = mergeCleanupPolicy(opts.policy);
  }
  if (opts.ownerActivity && typeof opts.ownerActivity === "object") {
    extState.lastOwnerActivityMs = new Map(
      Object.entries(opts.ownerActivity).map(([k, v]) => [String(k), Number(v) || 0])
    );
  }
  const policy = mergeCleanupPolicy(opts.mode ? { ...opts.policy, mode: opts.mode } : opts.policy);
  const dryRun = Boolean(opts.dryRun);
  const forceSafeReap = Boolean(opts.forceSafeReap);
  const keep = new Set((opts.keepTabIds || []).map(Number));
  const now = Number(opts.nowMs) > 0 ? Number(opts.nowMs) : Date.now();
  const snapshot = new Map(agentTabClaims);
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
    } catch (err) {
      console.warn("[fmu] tabGroups.query skipped:", err && err.message ? err.message : err);
    }
  }

  let claimsDirty = false;
  for (const [tid, claim] of snapshot) {
    if (agentTabClaims.get(tid) !== claim) continue;
    if (!liveIds.has(tid)) {
      agentTabClaims.delete(tid);
      lastClaimTouchSavedAt.delete(tid);
      claimsDirty = true;
    } else if (!dryRun && isKeepExpired(claim, now)) {
      releaseClaimKeep(claim);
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
    const cls = classifyAgentTab(t, claim, gTitle, now, extState.lastOwnerActivityMs);
    if (claim?.opened && keep.has(t.id)) {
      cls.bucket = "C";
      cls.reason = "keep";
    }
    if (cls.bucket === "user") counts.user += 1;
    else if (cls.bucket === "A") counts.bucketA += 1;
    else if (cls.bucket === "B") counts.bucketB += 1;
    else if (cls.bucket === "C") counts.bucketC += 1;
    if (cls.bucket !== "user" && cls.idleSec < policy.parkIdleSec) counts.active += 1;
    entries.push({
      tab: t,
      claim,
      lastUsedAt: claim && claim.lastUsedAt,
      generation: tabNavGenerations.get(t.id),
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
    const stillIdle = item => agentTabClaims.get(item.tab.id) === item.claim && item.claim.opened
      && item.claim.lastUsedAt === item.lastUsedAt && !item.claim.userTouched
      && tabNavGenerations.get(item.tab.id) === item.generation && !hasActiveDownloadForTab(item.tab.id)
      && !pendingGroupChecks.has(item.tab.id) && !isKeepHeld(item.claim, now);
    const protect = (item, reason) => {
      counts["bucket" + item.bucket]--;
      counts.bucketC++;
      item.bucket = "C";
      item.reason = reason;
    };
    const probe = async item => {
      const tid = item.tab.id;
      const liveTab = await chrome.tabs.get(tid).catch(() => null);
      if (!liveTab) return protect(item, "missing");
      const cls = classifyAgentTab(liveTab, agentTabClaims.get(tid), item.groupTitle, now);
      if (cls.bucket === "user" || cls.bucket === "C") return protect(item, cls.reason);
      if (!stillIdle(item) || liveTab.windowId !== item.tab.windowId
          || (liveTab.url || liveTab.pendingUrl) !== (item.tab.url || item.tab.pendingUrl)) {
        return protect(item, "recheck-protected");
      }
      const dom = await checkTabDomSafeToClose(tid, liveTab);
      if (!dom.safe) return protect(item, dom.reason);
      if (!stillIdle(item) || isTabInFlight(tid)) return protect(item, "claim-changed");
      return liveTab;
    };

    await mapTabs(reapCandidates, async ({ item, reapReason }) => {
      const tid = item.tab.id;
      const liveTab = await probe(item);
      if (!liveTab) return;
      if (!dryRun) {
        const closed = await closeChromeTabIgnoringBeforeUnload(tid, liveTab, () => stillIdle(item));
        if (!closed) return protect(item, "close-failed");
        reapedIdSet.add(tid);
        await forgetClosedTab(tid, item.claim);
      }
      item.action = dryRun ? "would-reap" : "reaped";
      reapedTabs.push({
        tabId: tid, url: String(liveTab.url || liveTab.pendingUrl || ""),
        title: String(liveTab.title || ""), groupTitle: item.groupTitle,
        bucket: item.bucket, reason: reapReason, closedAt: now
      });
      counts.reaped++;
    });

    await mapTabs(entries, async item => {
      const tid = item.tab.id;
      if (item.bucket !== "B" || plannedReapIds.has(tid) || item.discarded || item.idleSec < policy.parkIdleSec) return;
      const live = await probe(item);
      if (!live || isDiscardedTab(live)) return;
      if (!dryRun) {
        if (attachedDebuggers.has(tid) && chrome.debugger?.detach) {
          attachedDebuggers.delete(tid);
          debuggerLastUsedAt.delete(tid);
          verifiedRendererTabs.delete(tid);
          try { await chrome.debugger.detach({ tabId: tid }); } catch (err) { console.warn("[fmu] sweep debugger detach skipped:", err); }
        }
        if (!stillIdle(item) || isTabInFlight(tid)) return protect(item, "claim-changed");
        try {
          const replaced = await chrome.tabs.discard(tid);
          if (replaced?.id && replaced.id !== tid) {
            await migrateTabId(tid, replaced.id);
            item.tab = replaced;
          }
        } catch (_) {
          return protect(item, "discard-failed");
        }
        item.discarded = true;
        item.claim.parkedAt = now;
        claimsDirty = true;
      }
      item.action = dryRun ? "would-park" : "parked";
      parkedTabIds.push(item.tab.id);
      counts.parked++;
    });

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
          } catch (err) {
            console.warn("[fmu] sweep group collapse skipped:", err && err.message ? err.message : err);
          }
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
    ...skipSummary(entries.filter(item => item.action === "keep")
      .map(item => ({ tabId: item.tab.id, reason: item.reason }))),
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
      muted: Boolean(item.tab.mutedInfo && item.tab.mutedInfo.muted),
      discarded: Boolean(item.discarded),
      frozen: Boolean(item.tab.frozen),
      url: String(item.tab.url || item.tab.pendingUrl || ""),
      title: String(item.tab.title || ""),
      bucket: item.bucket,
      reason: item.reason,
      idleSec: item.idleSec,
      ownerIdleSec: item.ownerIdleSec,
      opened: Boolean(item.claim && item.claim.opened),
      ...(item.claim?.explicitOpen ? { explicitOpen: true } : {}),
      claimed: Boolean(item.claim),
      owner: String((item.claim && item.claim.owner) || ""),
      agent: String((item.claim && item.claim.agent) || ""),
      createdAt: Number((item.claim && item.claim.createdAt) || 0),
      lastUsedAt: Number((item.claim && item.claim.lastUsedAt) || 0),
      parentTabId: Number((item.claim && item.claim.parentTabId) || 0),
      userTouched: Boolean(item.claim && item.claim.userTouched),
      touchKind: String((item.claim && item.claim.touchKind) || ""),
      userTouchedAt: Number((item.claim && item.claim.userTouchedAt) || 0),
      keep: Boolean(item.claim && isKeepHeld(item.claim, now)),
      keepReason: String((item.claim && item.claim.keepReason) || ""),
      keepExpiresAt: Number((item.claim && item.claim.keepExpiresAt) || 0),
      ephemeral: Boolean(item.claim && item.claim.ephemeral),
      allowAudio: Boolean(item.claim && item.claim.allowAudio),
      autoMuted: Boolean(item.claim && item.claim.autoMuted),
      action: item.action
    }))
  };
}

export function claimUrlOrigin(rawUrl) {
  try {
    const u = new URL(String(rawUrl || ""));
    return u.host ? `${u.protocol}//${u.host}` : u.protocol;
  } catch (_) {
    return "";
  }
}

export async function restoreTabClaims(opts = {}) {
  await loadAgentTabClaims();
  const restored = [];
  const skipped = [];
  for (const rec of Array.isArray(opts.claims) ? opts.claims : []) {
    const tid = Number(rec && rec.tabId);
    if (!Number.isFinite(tid) || tid <= 0) continue;
    let tab = null;
    try { tab = await chrome.tabs.get(tid); } catch (_) { tab = null; }
    if (!tab || removedTabIds.has(tid)) {
      skipped.push({ tabId: tid, reason: "missing" });
      continue;
    }
    if (recentlyActivatedTabIds.get(tid)?.created) {
      skipped.push({ tabId: tid, reason: "replaced" });
      continue;
    }
    // Recheck after the await. A same-owner rebind can carry more recent activity than the ledger.
    const existing = agentTabClaims.get(tid);
    if (existing && (existing.opened || existing.userTouched || !existing.owner || existing.owner !== rec.owner)) {
      skipped.push({ tabId: tid, reason: "already-claimed" });
      continue;
    }
    const origin = claimUrlOrigin(tab.url || tab.pendingUrl);
    if (!rec.urlOrigin || origin !== String(rec.urlOrigin)) {
      skipped.push({ tabId: tid, reason: "origin-changed" });
      continue;
    }
    if (rec.windowId !== undefined && rec.windowId !== null && Number(rec.windowId) !== tab.windowId) {
      skipped.push({ tabId: tid, reason: "window-changed" });
      continue;
    }
    const next = normalizeClaimRecord({ ...rec, opened: true });
    if (!next.opened) {
      skipped.push({ tabId: tid, reason: "unverified" });
      continue;
    }
    if (recentlyActivatedTabIds.get(tid)?.activated) markUserTouch(next, "attached");
    if (existing) {
      next.lastUsedAt = Math.max(next.lastUsedAt, existing.lastUsedAt);
      if (existing.keep) {
        next.keep = true;
        next.keepReason = existing.keepReason;
        next.keepExpiresAt = existing.keepExpiresAt;
      }
    }
    agentTabClaims.set(tid, next);
    restored.push(tid);
  }
  if (restored.length > 0) await saveAgentTabClaims();
  return { restored, skipped };
}

async function forgetClosedTab(tid, claim) {
  attachedDebuggers.delete(tid);
  debuggerLastUsedAt.delete(tid);
  verifiedRendererTabs.delete(tid);
  initializedRuntimeTabs.delete(tid);
  await releaseTabClaims([tid], new Map([[tid, claim]]));
  for (const [sid, mappedTid] of sessionTabs) {
    if (mappedTid === tid) sessionTabs.delete(sid);
  }
}

export async function reapAgentTabs(opts = {}) {
  await loadAgentTabClaims();
  const keep = new Set((opts.keepTabIds || []).map(Number));
  const dryRun = Boolean(opts.dryRun);
  const allowProtectedPages = Boolean(opts.allowProtectedPages);
  const reason = String(opts.reason || "orphan");
  const now = Date.now();
  const reapedTabs = [];
  const skipped = [];
  const keepReleased = [];
  await mapTabs(opts.tabs || [], async rec => {
    const tid = Number(rec && rec.tabId);
    if (!Number.isFinite(tid) || tid <= 0) return;
    const skip = (why) => skipped.push({ tabId: tid, reason: why });
    let tab = null;
    try { tab = await chrome.tabs.get(tid); } catch (_) { tab = null; }
    if (!tab) return skip("missing");
    const claim = agentTabClaims.get(tid);
    if (!claim || !claim.opened) return skip("not-fmu-opened");
    if (keep.has(tid)) return skip("keep");
    if (rec.owner && claim.owner && claim.owner !== String(rec.owner)) return skip("owner-changed");
    if (rec.windowId != null && tab.windowId !== rec.windowId) return skip("window-changed");
    const lastUsedAt = claim.lastUsedAt;
    const generation = tabNavGenerations.get(tid);
    if (rec.lastUsedAt > 0 && lastUsedAt > rec.lastUsedAt) return skip("claim-changed");
    const url = String(tab.url || tab.pendingUrl || "");
    if (rec.urlOrigin && claimUrlOrigin(url) !== String(rec.urlOrigin)) return skip("origin-changed");
    const activity = tabActivityReason(tab);
    if (activity) return skip(activity);
    // Only the daemon can confirm owner death and grace. Match the exact
    // touch it saw, so a later human activation invalidates its decision.
    const touchProtected = () => claim.userTouched && !(
      claim.touchKind === "captcha-handoff" && rec.owner && (!claim.owner || claim.owner === rec.owner)
      && rec.releaseTouchAt > 0 && rec.releaseTouchAt === claim.userTouchedAt
      && claim.keepExpiresAt > 0 && now >= claim.keepExpiresAt
    );
    if (touchProtected()) return skip("user-touched");
    if (claim.keep) {
      if (isKeepHeld(claim, now)) return skip(claim.keepReason ? `keep:${claim.keepReason}` : "keep");
      if (!dryRun) {
        releaseClaimKeep(claim);
        keepReleased.push(tid);
      }
    }
    if (pendingGroupChecks.has(tid) || isTabInFlight(tid)) return skip("in-flight");
    if (hasActiveDownloadForTab(tid)) return skip("active-download");
    if (!allowProtectedPages) {
      const protectedReason = protectedPageReason(tab);
      if (protectedReason) return skip(protectedReason);
    }
    const domCheck = await checkTabDomSafeToClose(tid, tab, { allowProtectedPages });
    if (!domCheck.safe) return skip(domCheck.reason);
    const stillEligible = () => agentTabClaims.get(tid) === claim && claim.opened && claim.lastUsedAt === lastUsedAt
      && tabNavGenerations.get(tid) === generation && !hasActiveDownloadForTab(tid)
      && !pendingGroupChecks.has(tid) && !touchProtected() && !isKeepHeld(claim, now);
    if (!stillEligible() || isTabInFlight(tid)) {
      skip("claim-changed");
      return;
    }
    const entry = {
      tabId: tid,
      url,
      title: String(tab.title || ""),
      groupTitle: "",
      bucket: "orphan",
      reason,
      closedAt: now
    };
    if (dryRun) {
      reapedTabs.push(entry);
      return;
    }
    if (!(await closeChromeTabIgnoringBeforeUnload(tid, tab, stillEligible))) return skip("close-failed");
    await forgetClosedTab(tid, claim);
    reapedTabs.push(entry);
  });
  if (keepReleased.length > 0) await saveAgentTabClaims();
  if (!dryRun && reapedTabs.length > 0) {
    pushBridgeEvent({ type: "tabsReaped", tabs: reapedTabs });
  }
  return { dryRun, reapedTabs, ...skipSummary(skipped), keepReleased };
}

export async function sweepAgentTabs(opts = {}) {
  if (extState.activeSweepPromise) {
    try { await extState.activeSweepPromise; } catch (err) { console.warn("[fmu] previous sweep failed:", err && err.message ? err.message : err); }
  }
  const run = sweepAgentTabsImpl(opts);
  extState.activeSweepPromise = run;
  try {
    return await run;
  } finally {
    if (extState.activeSweepPromise === run) extState.activeSweepPromise = null;
  }
}

export function recyclableBlank(tab) {
  return tab && tab.id !== undefined && !tab.active && !tab.pinned && !tab.audible && !isDiscardedTab(tab)
    && BLANK_OR_ERROR_URL_RE.test(tab.url || "") && BLANK_OR_ERROR_URL_RE.test(tab.pendingUrl || "");
}

export async function findRecyclableBlankTab(owner, sessionName, targetWindowId = undefined) {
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
    if (!recyclableBlank(t) || pendingGroupChecks.has(t.id) || isTabInFlight(t.id)) continue;
    const claim = agentTabClaims.get(t.id);
    if (!claim || !claim.opened || claim.userTouched || claim.keep) continue;
    if (owner) {
      if (claim.owner && claim.owner !== owner) continue;
      if (!claim.owner && (targetGroupId === undefined || t.groupId !== targetGroupId)) continue;
    } else if (targetGroupId !== undefined && t.groupId !== targetGroupId) {
      continue;
    }
    if (targetWindowId !== undefined && t.windowId !== targetWindowId) continue;
    candidates.push({ tab: t, claim, sameGroup: targetGroupId !== undefined && t.groupId === targetGroupId });
  }
  candidates.sort((a, b) => Number(b.sameGroup) - Number(a.sameGroup));
  return candidates[0] || null;
}

export async function findGroupWindowId(sessionName = "Agent", targetWindowId = undefined) {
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
    } catch (err) {
      console.warn("[fmu] resolveExistingSessionGroup lookup skipped:", err && err.message ? err.message : err);
    }
  }
  return { groupId: undefined, windowId: undefined };
}

export async function ensureAgentGroupImpl(tabId, sessionName = "Agent", color = "blue", targetWindowId = undefined, requireCurrent = null) {
  await rememberAgentGroupTitle(sessionName);
  const { groupId: existingGid } = await findGroupWindowId(sessionName, targetWindowId);
  let groupId = existingGid;
  if (groupId !== undefined) {
    requireCurrent?.();
    try {
      markFmuGroupingTabs([tabId], groupId);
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
  const createGroup = opts => {
    const pending = Promise.resolve().then(() => {
      requireCurrent?.();
      return chrome.tabs.group(opts);
    });
    markFmuGroupingTabs([tabId], pending);
    return pending;
  };
  try {
    groupId = await createGroup(groupOpts);
  } catch (_) {
    groupId = await createGroup({ tabIds: [tabId] });
  }
  requireCurrent?.();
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

export async function ensureAgentGroup(tabId, sessionName = "Agent", color = "blue", targetWindowId = undefined, requireCurrent = null) {
  const lockKey = String(sessionName || "Agent");
  const prev = ensureAgentGroupChains.get(lockKey) || Promise.resolve();
  const run = prev.catch(() => {}).then(() => ensureAgentGroupImpl(tabId, sessionName, color, targetWindowId, requireCurrent));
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

export async function closeChromeTabIgnoringBeforeUnload(tabId, tabObj = null, canClose = null, force = false) {
  if (tabId === undefined || tabId === null || (canClose && ((!force && isTabInFlight(tabId)) || !canClose()))) return false;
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
      !force && chrome.debugger
      && typeof chrome.debugger.sendCommand === "function"
      && (!info || (!isDiscardedTab(info) && isDebuggableTabUrl(rawUrl)))
    );
    if (canUseCdp) {
      try {
        await withTimeout(ensureDebuggerAndFocusEmulation(tabId), 1500, "debugger attach timed out");
        if (canClose && !canClose()) return false;
        try {
          await withTimeout(
            chrome.debugger.sendCommand({ tabId }, "Page.handleJavaScriptDialog", { accept: true }),
            350,
            "dialog dismiss timed out"
          );
        } catch (err) {
          console.warn("[fmu] closeTab pre-close dialog dismiss skipped:", err && err.message ? err.message : err);
        }
        if (canClose && !canClose()) return false;
        await withTimeout(
          chrome.debugger.sendCommand({ tabId }, "Page.close", {}),
          1500,
          "Page.close timed out"
        );
        if (await waitForTabRemoved(tabId, 400)) {
          return true;
        }
      } catch (err) {
        console.warn("[fmu] CDP Page.close fallback to chrome.tabs.remove:", err && err.message ? err.message : err);
      }
    }
    if (chrome.tabs && typeof chrome.tabs.remove === "function") {
      try {
        if (canClose && !canClose()) return false;
        await withTimeout(chrome.tabs.remove(tabId), 2000, "chrome.tabs.remove timed out");
        return true;
      } catch (_) {
        if (canUseCdp) {
          try {
            await chrome.debugger.sendCommand({ tabId }, "Page.handleJavaScriptDialog", { accept: true });
            if (await waitForTabRemoved(tabId, 400)) return true;
          } catch (err) {
            console.warn("[fmu] post-remove dialog dismiss skipped:", err && err.message ? err.message : err);
          }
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
