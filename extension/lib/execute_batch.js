// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import {
  attachedDebuggers,
  currentTabNavGeneration,
  initializedRuntimeTabs,
  recycleChecks,
  strictCspHosts,
  lastActiveTabByWindow,
  agentActionRestoreTab,
  fileChooserInterceptSeq,
  extState,
  getHostname,
  isNavigationError,
  withTimeout
} from "./state.js";
import {
  loadStrictCspHosts,
  rememberStrictCspHost,
  enableFetchDownloadInterception,
  waitForTabLoad,
  sendDebuggerCommand,
  waitForNavigationSettlement,
  getLiveTabOrThrow,
  ensureResponsiveTabDebugger,
  evalInTab
} from "./debugger.js";
import { prepareAutofill, topDocument } from "./autofill.js";
import { stopLiveScreencast, clearPendingPreview, scheduleAsyncPreviewPush } from "./screencast.js";
import { dispatchCdpInput, dispatchHumanizedClick } from "./cdp_input.js";
import { evalStepCodeOnTab, setInputFilesOnTab } from "./eval_upload.js";
import { rememberAgentTabUrl, beginAgentDownloadAction, endAgentDownloadAction } from "./downloads.js";
import { maybeAutoMuteTab } from "./tab_claims.js";

function urlMatchesTarget(liveUrl, requestedUrl) {
  const live = String(liveUrl || "").trim();
  const req = String(requestedUrl || "").trim();
  if (!live || !req) return false;
  if (live === req) return true;
  let liveParsed, reqParsed;
  try {
    liveParsed = new URL(live);
    reqParsed = new URL(req);
  } catch (_) {
    return false;
  }
  if (liveParsed.origin !== reqParsed.origin) return false;
  if ((reqParsed.pathname === "" || reqParsed.pathname === "/") && !reqParsed.search && !reqParsed.hash) {
    return true;
  }
  return liveParsed.href.replace(/\/+$/, "") === reqParsed.href.replace(/\/+$/, "");
}

export async function handleExecuteBatch(id, params) {
  clearPendingPreview();
  const { tabId, runtimeJs, runtimeVersion, batchReq, guardedSteps, ...restParams } = params;
  const guarded = Array.isArray(guardedSteps) || Boolean(batchReq?.formTarget);
  const reqPayload = batchReq || (guarded ? { ...restParams, guarded, steps: guardedSteps } : restParams);
  const formTarget = reqPayload.formTarget;
  if (formTarget && formTarget.tabId !== tabId) throw new Error("Form target tab mismatch");
  if (runtimeJs) {
    extState.cachedRuntimeJs = runtimeJs;
  }
  if (runtimeVersion) {
    extState.cachedRuntimeVersion = String(runtimeVersion);
  }
  const effectiveRuntimeJs = runtimeJs || extState.cachedRuntimeJs;
  const effectiveRuntimeVer = String(runtimeVersion || extState.cachedRuntimeVersion || "init");
  stopLiveScreencast(tabId);

  let navWaitMs = 0;
  let curTabUrl = "";
  let curTab = await getLiveTabOrThrow(tabId);
  if (curTab) {
    if (curTab.audible) {
      void maybeAutoMuteTab(tabId, curTab);
    }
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
      curTab = await getLiveTabOrThrow(tabId);
      if (curTab) curTabUrl = String(curTab.url || curTab.pendingUrl || curTabUrl);
    }
  }
  if (formTarget && (curTab?.id !== tabId || curTab.pendingUrl
      || (formTarget.windowId !== undefined && formTarget.windowId !== curTab.windowId)
      || new URL(curTabUrl).origin !== formTarget.origin)) {
    throw new Error("Form target tab or origin mismatch");
  }
  if (formTarget?.documentId && await topDocument(tabId, formTarget.origin) !== formTarget.documentId) {
    throw new Error("Autofill document changed. Prepare the form again.");
  }
  if (formTarget?.url && !urlMatchesTarget(curTabUrl, formTarget.url)) {
    throw new Error("Form target URL path mismatch");
  }
  recycleChecks.get(tabId)?.();
  await ensureResponsiveTabDebugger(tabId, curTabUrl, 3000);

  const formGeneration = formTarget ? currentTabNavGeneration(tabId) : null;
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
    if (payloadObj.steps?.length === 1 && payloadObj.steps[0].op === "prepareAutofill") {
      if (curTab?.id !== tabId || curTab.pendingUrl || curTab.discarded) throw new Error("Autofill tab changed");
      return prepareAutofill(tabId, curTabUrl, payloadObj.steps[0].selector);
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
    const expectMs = payloadObj.expect ? Number(payloadObj.expect.timeoutMs ?? 3000) : 0;
    const batchEvalTimeoutMs = Math.max(15000, stepBudgetMs + expectMs + 10000);
    // Check the executing document before passing values to any page function.
    const call = `window.__fmu.executeBatch(${JSON.stringify(payloadObj || {})})`;
    const reqUrlTarget = formTarget?.url ? new URL(formTarget.url) : null;
    const strictTargetUrl = reqUrlTarget
      && !((reqUrlTarget.pathname === "" || reqUrlTarget.pathname === "/") && !reqUrlTarget.search && !reqUrlTarget.hash)
      ? reqUrlTarget.href.replace(/\/+$/, "")
      : null;
    const batchExpr = formTarget
      ? `if (location.origin !== ${JSON.stringify(formTarget.origin)}) throw new Error("Form target origin mismatch");
         ${strictTargetUrl ? `if (location.href.replace(/\\/+$/, "") !== ${JSON.stringify(strictTargetUrl)}) throw new Error("Form target URL path mismatch");` : ""}
         if (!window.__fmu?.formTargets) throw new Error("Form runtime unavailable");
         ${formTarget.document ? `if (window.__fmuStore?.waitDocument !== ${JSON.stringify(formTarget.document)}) throw new Error("Autofill document changed. Prepare the form again.");` : ""}
         ${call}`
      : call;
    try {
      return await withTimeout(
        evalInTab(tabId, batchExpr, true),
        batchEvalTimeoutMs,
        `Tab ${tabId} (${curTabUrl || "about:blank"}) timed out during executeBatch after ${batchEvalTimeoutMs}ms`
      );
    } catch (runErr) {
      if (guarded) {
        initializedRuntimeTabs.delete(tabId);
        throw runErr;
      }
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
  const formBatch = formTarget || origSteps.some(s => /^(fill|set|type|select|upload|webmcp|calltool)$/i.test(s.op || s.action));
  rememberAgentTabUrl(tabId, curTabUrl);
  const trackDownloadAction = origSteps.length > 0;
  if (trackDownloadAction) {
    beginAgentDownloadAction(tabId, curTabUrl);
    if (attachedDebuggers.has(tabId)) {
      await enableFetchDownloadInterception(tabId);
    }
  }
  try {
  const tabHost = getHostname(curTabUrl);
  if (tabHost) await loadStrictCspHosts();
  const isPureEvalOnKnownCspHost = (
    tabHost
    && strictCspHosts.has(tabHost)
    && origSteps.length > 0 && !reqPayload.batchId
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
        const evalBox = await evalStepCodeOnTab(tabId, code, reqPayload.macroDocument);
        if (evalBox && evalBox.hasValue) preEvals.push(evalBox.text);
        if (reqPayload && reqPayload.returnRawEval) {
          preRaws.push(evalBox && evalBox.hasValue ? evalBox.raw : null);
        }
      } catch (evalErr) {
        if (guarded) throw evalErr;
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
      if (tabHost && strictCspHosts.has(tabHost)) sliceReq.strictCsp = true;

      try {
        batchRes = await injectAndRunBatch(sliceReq, forceReinit);
        forceReinit = false;
      } catch (batchErr) {
        if (guarded) throw batchErr;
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
      if (formTarget && currentTabNavGeneration(tabId) !== formGeneration) {
        throw new Error("Form target changed during execution");
      }
      if (formBatch && accErrors.length) throw new Error(accErrors.join("; "));
      if (formBatch && [batchRes, ...(batchRes?.stepResults || [])].some(
        r => !r || r.error || r.ok === false || r.success === false || ["failed", "error"].includes(r.status)
      )) throw new Error("Form step failed");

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
              await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x: cdpPt.x, y: cdpPt.y, button: "none" }, formGeneration);
              await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mousePressed", x: cdpPt.x, y: cdpPt.y, button: "left", buttons: 1, clickCount: 1 }, formGeneration);
              await sendDebuggerCommand(tabId, "Input.dispatchMouseEvent", { type: "mouseReleased", x: cdpPt.x, y: cdpPt.y, button: "left", buttons: 0, clickCount: 1 }, formGeneration);
            }
          } else if (cdpInp) {
            await dispatchCdpInput(tabId, cdpInp);
          }
        } catch (clickErr) {
          if (guarded || formBatch) throw clickErr;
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
                } catch (_) {
                  samePath = false;
                }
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
          } catch (err) {
            console.warn("[fmu] post-click tab check failed:", err && err.message ? err.message : err);
          }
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
        if (guarded) throw new Error("Guarded batch interrupted by navigation");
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
          const evalBox = await evalStepCodeOnTab(tabId, esc.code, reqPayload.macroDocument);
          if (evalBox && evalBox.hasValue) {
            batchRes.evalOutputs.push(evalBox.text);
          }
          if (reqPayload && reqPayload.returnRawEval) {
            batchRes.rawEvalValues.push(evalBox && evalBox.hasValue ? evalBox.raw : null);
          }
        } catch (evalErr) {
          if (guarded) throw evalErr;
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
          } catch (err) {
            console.warn("[fmu] wait_eval_csp poll error:", err && err.message ? err.message : err);
          }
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
        const files = stepObj.files ?? stepObj.value ?? stepObj.text;
        if (!esc.uid || !files) {
          esc.handled = true;
          batchRes.errors.push(!esc.uid
            ? `step ${esc.step || 1} (upload): no <input type="file"> uid resolved for target; refusing to fall back to an unrelated input[type="file"]`
            : `step ${esc.step || 1} (upload): missing file path`);
          break;
        }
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
            break;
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
      } catch (err) {
        console.warn("[fmu] post-escalation snapshot refresh failed:", err && err.message ? err.message : err);
      }
    }
  }
  if (batchRes && typeof batchRes === "object" && navWaitMs > 0) {
    batchRes.navWaitMs = Math.round(navWaitMs * 100) / 100;
  }
  if (batchRes && !reqPayload.skipPreview && !reqPayload.skipSnapshot && !batchRes.needs_replan) {
    scheduleAsyncPreviewPush(tabId);
  }
  if (guarded && batchRes) {
    batchRes.guarded = true;
    if (batchRes.rawEvalValues?.some(v => v?.waitError)) initializedRuntimeTabs.delete(tabId);
  }
  return { id, result: batchRes };
  } finally {
    if (trackDownloadAction) endAgentDownloadAction();
  }
}
