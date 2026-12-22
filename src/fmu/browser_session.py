# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Per-tab browser session wrapper and worker-thread proxy for Faster Mac Use."""

from __future__ import annotations

import base64
from pathlib import Path
import re
import struct
import threading
import time
from typing import Any, TYPE_CHECKING

from fmu import browser_cdp as _browser_cdp
from fmu.browser_cdp import (
    _BROWSER_OPS_ERRORS,
    _LINE_UID_RE,
    _PREVIEW_FILE_LOCK,
    _is_navigation_error,
    _preview_enabled,
    _same_origin_and_path,
    _write_web_preview_b64,
)
from fmu.browser_runtime_js import IN_PAGE_RUNTIME_JS, _UID_BOXES_JS

if TYPE_CHECKING:
    from fmu.browser_engine import BrowserEngine


class _ThreadProxy:
    """Forwards Playwright object attribute/method access onto the dedicated Playwright worker thread."""

    def __init__(self, engine: BrowserEngine, target: Any) -> None:
        object.__setattr__(self, "_engine", engine)
        object.__setattr__(self, "_target", target)

    def __bool__(self) -> bool:
        tgt = object.__getattribute__(self, "_target")
        return bool(tgt)

    def __getattr__(self, name: str) -> Any:
        eng: BrowserEngine = object.__getattribute__(self, "_engine")
        tgt: Any = object.__getattribute__(self, "_target")
        attr = eng._run_sync(lambda: getattr(tgt, name))
        if callable(attr):

            def _call(*args: Any, **kwargs: Any) -> Any:
                res = eng._run_sync(lambda: getattr(tgt, name)(*args, **kwargs))
                if res is not None and not isinstance(
                    res, (bool, int, float, str, bytes, list, dict, tuple, set)
                ):
                    return _ThreadProxy(eng, res)
                return res

            return _call
        if attr is not None and not isinstance(
            attr, (bool, int, float, str, bytes, list, dict, tuple, set)
        ):
            return _ThreadProxy(eng, attr)
        return attr


def _append_uid_boxes(sess: Any, lines: list[str]) -> list[str]:
    uids = [m.group(1) for line in lines if isinstance(line, str) and (m := _LINE_UID_RE.match(line))]
    if not uids:
        return lines
    boxes = sess._raw_page.evaluate(_UID_BOXES_JS, uids) or {}
    out_lines: list[str] = []
    for line in lines:
        m = _LINE_UID_RE.match(line) if isinstance(line, str) else None
        box = boxes.get(m.group(1)) if m else None
        out_lines.append(f"{line} box={','.join(str(int(v)) for v in box)}" if box else line)
    return out_lines


class BrowserTabSession:
    def __init__(
        self,
        engine: BrowserEngine,
        tab_id: str,
        page: Any,
        cdp_session: Any,
        group_name: str = "Agent",
        group_color: str = "blue",
        last_url: str = "about:blank",
        last_title: str = "",
        is_extension: bool = False,
    ) -> None:
        self._engine = engine
        self.tab_id = tab_id
        self.preview_agent = tab_id.split(":", 1)[0] if ":" in tab_id else "default"
        self._raw_page = page
        self._raw_cdp = cdp_session
        self.page = _ThreadProxy(engine, page)
        self.cdp = _ThreadProxy(engine, cdp_session)
        self.group_name = group_name
        self.group_color = group_color
        self.last_url = last_url
        self._intended_url = last_url
        self.last_title = last_title
        self.is_extension = is_extension
        now = time.time()
        self.created_at: float = now
        self.last_used_at: float = now
        self.ephemeral: bool = False
        self.keep: bool = False
        self.keep_reason: str = ""
        self.allow_audio: bool = False
        self._exec_lock = threading.RLock()
        self.documented = False
        self._documented_agents: set[str] = set()
        self._focus_emulated = False
        self._runtime_ensured = False
        self._ocr_checked = False
        self._ocr_populated = False
        self._last_ocr_items: list[dict[str, Any]] = []
        self._screencast_attached = False
        self._screencast_running = False
        self._last_preview_push_mono = 0.0
        self.last_preview_path: str | None = None
        self.last_vw: int = 1280
        self.last_vh: int = 800
        self._custom_viewport: bool = False
        self._last_layout_sig: str = ""
        self._last_eval_outputs: dict[str, str] = {}
        self._diag_lock = threading.Lock()
        self._diagnostics: list[dict[str, Any]] = []
        self._unreported_diags: list[dict[str, Any]] = []
        self._net_capture_lock = threading.Lock()
        self._net_capture_active: bool = False
        self._net_capture_records: list[dict[str, Any]] = []
        self._net_action_seq: int = 0
        self._net_action_log: list[dict[str, Any]] = []
        if not is_extension and hasattr(page, "on"):
            try:
                page.on("framenavigated", self._on_playwright_main_nav)
                page.on("pageerror", self._on_playwright_pageerror)
                page.on("console", self._on_playwright_console)
                page.on("response", self._on_playwright_response)
                page.on("requestfailed", self._on_playwright_requestfailed)
            except _BROWSER_OPS_ERRORS:
                pass

    def touch(self, now: float | None = None) -> None:
        self.last_used_at = time.time() if now is None else float(now)

    def record_diagnostic(
        self,
        kind: str,
        message: str,
        *,
        url: str = "",
        status: int | None = None,
    ) -> None:
        msg = str(message or "").strip()
        if not msg:
            return
        u = str(url or "").strip()
        if u.endswith("/favicon.ico") or "/favicon.ico" in msg:
            return
        if "Refused to evaluate a string as JavaScript" in msg:
            return
        entry: dict[str, Any] = {"kind": kind, "message": msg[:500]}
        if u:
            entry["url"] = u
        if status is not None:
            entry["status"] = int(status)
        with self._diag_lock:
            self._diagnostics.append(entry)
            if len(self._diagnostics) > 60:
                del self._diagnostics[:-60]
            self._unreported_diags.append(entry)
            if len(self._unreported_diags) > 60:
                del self._unreported_diags[:-60]

    def get_diagnostics(self, *, clear: bool = False) -> list[dict[str, Any]]:
        with self._diag_lock:
            items = [dict(d) for d in self._diagnostics]
            if clear:
                self._diagnostics.clear()
                self._unreported_diags.clear()
            return items

    def clear_diagnostics(self) -> None:
        with self._diag_lock:
            self._diagnostics.clear()
            self._unreported_diags.clear()

    def consume_unreported_diagnostics(self) -> list[dict[str, Any]]:
        with self._diag_lock:
            if not self._unreported_diags:
                return []
            items = list(self._unreported_diags)
            self._unreported_diags.clear()
            return items

    def _on_playwright_pageerror(self, exc: Any) -> None:
        self.record_diagnostic("pageerror", str(exc), url=self.last_url)

    def _on_playwright_console(self, msg: Any) -> None:
        if msg.type != "error":
            return
        txt = str(msg.text or "").strip()
        if txt.startswith("Failed to load resource:"):
            return
        loc = msg.location or {}
        self.record_diagnostic("console.error", txt, url=str(loc.get("url") or self.last_url))

    def _on_playwright_response(self, resp: Any) -> None:
        status = int(resp.status)
        req = resp.request
        u = str(resp.url or "")
        rtype = str(getattr(req, "resource_type", "") or "")
        if rtype in ("document", "fetch", "xhr"):
            ct = ""
            try:
                ct = str(resp.headers.get("content-type") or "")
            except Exception:
                ct = ""
            if status == 200 and str(req.method or "").upper() == "GET" and rtype in ("fetch", "xhr") and "json" in ct.lower():
                auto_h = getattr(self._engine, "auto_headlessifier", None)
                if auto_h is not None:
                    auto_h.on_json_endpoint_hint(u, method="GET", status=200, mime_type=ct, page_url=self.last_url)
            if self._net_capture_active and 200 <= status < 300:
                body_txt = None
                if any(k in ct.lower() for k in ("json", "graphql", "text/plain", "xml")):
                    try:
                        body_txt = str(resp.text() or "")[:524288]
                    except Exception:
                        body_txt = None
                req_hdrs = {}
                try:
                    req_hdrs = dict(req.headers or {})
                except Exception:
                    req_hdrs = {}
                post_data = None
                try:
                    post_data = req.post_data
                except Exception:
                    post_data = None
                with self._net_capture_lock:
                    if len(self._net_capture_records) < 200:
                        self._net_capture_records.append(
                            {
                                "ts": time.time(),
                                "action_seq": self._net_action_seq,
                                "url": u,
                                "method": str(req.method or "GET").upper(),
                                "status": status,
                                "mime_type": ct,
                                "resource_type": rtype,
                                "request_headers": req_hdrs,
                                "request_body": post_data[:65536] if isinstance(post_data, str) else None,
                                "response_body": body_txt,
                            }
                        )
        if status < 400:
            return
        if rtype not in ("document", "fetch", "xhr"):
            return
        self.record_diagnostic("http", f"{status} {req.method} {u}", url=u, status=status)

    def _on_playwright_requestfailed(self, req: Any) -> None:
        if req.resource_type not in ("document", "fetch", "xhr"):
            return
        fail = req.failure
        err_txt = str(fail.get("errorText") if isinstance(fail, dict) else (fail or "failed"))
        if "ERR_ABORTED" in err_txt:
            return
        u = str(req.url or "")
        self.record_diagnostic("network", f"{req.method} {u} ({err_txt})", url=u)

    def _on_playwright_main_nav(self, frame: Any) -> None:
        try:
            if frame == self._raw_page.main_frame:
                new_u = str(getattr(self._raw_page, "url", "") or "")
                if not _same_origin_and_path(self.last_url, new_u):
                    self._runtime_ensured = False
                    self._ocr_checked = False
                    self._ocr_populated = False
                    self._focus_emulated = False
                if new_u:
                    self.last_url = new_u
                    self._engine._tab_last_urls[self.tab_id] = new_u
        except Exception:
            self._runtime_ensured = False
            self._ocr_checked = False

    def enable_background_focus_emulation(self) -> None:
        if self._focus_emulated:
            return
        if self.is_extension:
            self._focus_emulated = True
            return
        try:
            self._raw_cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except _BROWSER_OPS_ERRORS:
            pass
        try:
            self._raw_cdp.send("Page.setWebLifecycleState", {"state": "active"})
        except _BROWSER_OPS_ERRORS:
            pass
        self._focus_emulated = True

    def start_playwright_screencast(self) -> None:
        # Playwright Python sync_api uses greenlet fiber switching; calling cdp.send()
        # inside a cdp.on("Page.screencastFrame") callback is re-entrant and leaves frames
        # unacknowledged during page.evaluate(), backpressuring Chromium's compositor
        # requestAnimationFrame(). On Playwright tabs we push crisp Page.captureScreenshot
        # frames on navigation, mid-batch boundaries, and post-batch completion instead.
        return

    def stop_playwright_screencast(self) -> None:
        return

    def capture_viewport_preview(self) -> str | None:
        if not _preview_enabled():
            return None
        try:
            if self.is_extension:
                chrome_tid = getattr(self._raw_page, "chrome_tab_id", None)
                if not chrome_tid:
                    return self.last_preview_path
                prev = self._engine._ext_bridge.call_rpc(
                    "capturePreview", {"tabId": chrome_tid, "maxWidth": 1440}, timeout=1.5
                )
                if isinstance(prev, dict) and isinstance(prev.get("jpeg"), str):
                    p_path = _write_web_preview_b64(prev["jpeg"])
                    if p_path:
                        self.last_preview_path = p_path
                        if prev.get("vw"):
                            self.last_vw = int(prev["vw"])
                        if prev.get("vh"):
                            self.last_vh = int(prev["vh"])
                        return p_path
                return self.last_preview_path

            page_x = 0.0
            page_y = 0.0
            vw = self.last_vw or 1280
            vh = self.last_vh or 800
            try:
                metrics = self._raw_cdp.send("Page.getLayoutMetrics", {})
                vp = (metrics or {}).get("cssVisualViewport") or (metrics or {}).get("visualViewport") or {}
                if float(vp.get("clientWidth") or 0) > 80 and float(vp.get("clientHeight") or 0) > 60:
                    page_x = max(0.0, float(vp.get("pageX") or 0.0))
                    page_y = max(0.0, float(vp.get("pageY") or 0.0))
                    vw = int(round(float(vp["clientWidth"])))
                    vh = int(round(float(vp["clientHeight"])))
            except _BROWSER_OPS_ERRORS:
                pass
            scale = min(1.0, max(0.25, 1440.0 / max(320, vw)))
            shot = self._raw_cdp.send(
                "Page.captureScreenshot",
                {
                    "format": "jpeg",
                    "quality": 68,
                    "optimizeForSpeed": True,
                    "clip": {
                        "x": page_x,
                        "y": page_y,
                        "width": vw,
                        "height": vh,
                        "scale": scale,
                    },
                },
            )
            b64_data = shot.get("data") if isinstance(shot, dict) else None
            p_path = _write_web_preview_b64(b64_data)
            if p_path:
                self.last_preview_path = p_path
                self.last_vw = vw
                self.last_vh = vh
                return p_path
        except _BROWSER_OPS_ERRORS:
            pass
        return self.last_preview_path

    def capture_screenshot(
        self,
        path: str | None = None,
        *,
        full_page: bool = False,
    ) -> tuple[str, int, int]:
        cdp_params: dict[str, Any] = {"format": "png"}
        if full_page:
            metrics = self._raw_cdp.send("Page.getLayoutMetrics", {}) or {}
            cs = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
            cw = max(1, int(round(float(cs.get("width") or self.last_vw or 1280))))
            ch = max(1, min(16384, int(round(float(cs.get("height") or self.last_vh or 800)))))
            cdp_params["captureBeyondViewport"] = True
            cdp_params["clip"] = {"x": 0, "y": 0, "width": cw, "height": ch, "scale": 1}
        shot = self._raw_cdp.send("Page.captureScreenshot", cdp_params)
        b64_data = shot.get("data") if isinstance(shot, dict) else None
        if not isinstance(b64_data, str) or not b64_data:
            raise RuntimeError(f"Page.captureScreenshot returned empty data on tab {self.tab_id}")
        raw = base64.b64decode(b64_data)
        if path and str(path).strip():
            dest = Path(str(path).strip()).expanduser().resolve()
        else:
            with _PREVIEW_FILE_LOCK:
                _browser_cdp._SCREENSHOT_SEQ += 1
                seq = _browser_cdp._SCREENSHOT_SEQ
            safe_tab = re.sub(r"[^a-zA-Z0-9_.-]+", "_", self.tab_id)
            dest = self._engine._backend.browser_paths.temp_dir() / f"fmu-screenshot-{safe_tab}-{seq}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        img_w = self.last_vw or 1280
        img_h = self.last_vh or 800
        if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
            img_w, img_h = struct.unpack(">II", raw[16:24])
        return str(dest), int(img_w), int(img_h)

    def set_viewport(
        self,
        width: int | None = None,
        height: int | None = None,
        *,
        scale: float = 1.0,
        mobile: bool | None = None,
        reset: bool = False,
    ) -> tuple[int, int]:
        if reset or width is None or height is None:
            self._custom_viewport = False
            self._last_layout_sig = ""
            try:
                self._raw_cdp.send("Emulation.clearDeviceMetricsOverride", {})
            except _BROWSER_OPS_ERRORS:
                pass
            if not self.is_extension and not self._engine._is_cdp_chrome:
                self._raw_page.set_viewport_size({"width": 1280, "height": 800})
                self.last_vw, self.last_vh = 1280, 800
            else:
                try:
                    metrics = self._raw_cdp.send("Page.getLayoutMetrics", {}) or {}
                    vp = metrics.get("cssVisualViewport") or metrics.get("visualViewport") or {}
                    if vp.get("clientWidth") and vp.get("clientHeight"):
                        self.last_vw = int(round(float(vp["clientWidth"])))
                        self.last_vh = int(round(float(vp["clientHeight"])))
                except _BROWSER_OPS_ERRORS:
                    pass
            try:
                self._raw_page.evaluate(
                    "() => { window.__fmuExpectedViewport = null; if (window.__fmuStore) window.__fmuStore.mutationSeq++; }"
                )
            except _BROWSER_OPS_ERRORS:
                pass
            return self.last_vw, self.last_vh

        w = max(200, int(round(float(width))))
        h = max(160, int(round(float(height))))
        sc = max(0.25, float(scale or 1.0))
        is_mob = bool(mobile) if mobile is not None else False
        if not self.is_extension and not self._engine._is_cdp_chrome:
            self._raw_page.set_viewport_size({"width": w, "height": h})
        self._raw_cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": w,
                "height": h,
                "deviceScaleFactor": sc,
                "mobile": is_mob,
            },
        )
        try:
            self._raw_page.evaluate(
                f"() => {{ window.__fmuExpectedViewport = {{ width: {w}, height: {h} }}; if (window.__fmuStore) window.__fmuStore.mutationSeq++; }}"
            )
        except _BROWSER_OPS_ERRORS:
            pass
        self._custom_viewport = True
        self._last_layout_sig = ""
        self.last_vw = w
        self.last_vh = h
        return w, h

    def ensure_runtime(self, force: bool = False) -> None:
        if self.is_extension and not force:
            self._runtime_ensured = True
            return
        if self._runtime_ensured and not force:
            return
        max_attempts = 12 if self.is_extension else 6
        for attempt in range(max_attempts):
            try:
                self._raw_page.evaluate(IN_PAGE_RUNTIME_JS)
                self._runtime_ensured = True
                return
            except Exception as exc:
                if not _is_navigation_error(exc) or attempt + 1 >= max_attempts:
                    raise
                if not self.is_extension:
                    if hasattr(self._raw_page, "is_closed") and self._raw_page.is_closed():
                        raise
                    try:
                        self._raw_page.wait_for_load_state("domcontentloaded", timeout=10000)
                    except _BROWSER_OPS_ERRORS:
                        pass
                    time.sleep(min(0.03 * (attempt + 1), 0.15))
                    self._focus_emulated = False
                    self.enable_background_focus_emulation()
                else:
                    if hasattr(self._raw_page, "is_closed") and self._raw_page.is_closed():
                        raise
                    bridge = getattr(self._raw_page, "_bridge", None)
                    chrome_tid = getattr(self._raw_page, "chrome_tab_id", None)
                    if bridge is not None and chrome_tid is not None and hasattr(bridge, "call_rpc"):
                        settle_deadline = time.monotonic() + min(0.5 * (attempt + 1), 1.5)
                        while time.monotonic() < settle_deadline:
                            try:
                                info = bridge.call_rpc("getTabInfo", {"tabId": chrome_tid}, timeout=1.5)
                                if isinstance(info, dict):
                                    if info.get("found") is False:
                                        raise RuntimeError(
                                            f"Tab {chrome_tid} was closed during navigation"
                                        ) from exc
                                    if info.get("url"):
                                        self._raw_page.url = str(info["url"])
                                    if info.get("status") == "complete" and not info.get("pendingUrl"):
                                        break
                            except _BROWSER_OPS_ERRORS:
                                break
                            time.sleep(0.08)
                    time.sleep(min(0.15 * (attempt + 1), 0.5))
