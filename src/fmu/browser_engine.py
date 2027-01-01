# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Browser Interaction Engine: Unfocused 'Agent' tabs, Outbound MV3 WebSocket Bridge, Multi-Cursor Isolation, Focus Emulation, WeakRef UIDs, Native + Virtual WebMCP Macros, <canvas> Vision OCR Fusion, and CRC-32 Delta Reader."""

from __future__ import annotations
import base64
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import copy_context
from functools import partial
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import threading
import time
from urllib.parse import urlparse
from typing import Any, Callable, Iterator

from fmu.autofill_extract import normalize_target_origin
from fmu.platform import PlatformBackend, get_platform_backend
from fmu.prefs import get_tab_cleanup_policy, load_prefs
from fmu.request import FORM_ORIGIN_KEYS, has_form_steps, listener_deadline, requires_form_target, step_wait_ms, upload_paths, validate_execution, visual_request
from fmu.sessions import SessionRegistry, proc_info
from fmu.tab_ledger import TabLedger, ledger_claims_payload, sanitize_url, tab_key
from fmu.stop_control import (
    USER_STOPPED_ERROR,
    interruptible_sleep,
    is_user_stopped,
    notify_menubar_status,
)
from fmu.telemetry import (
    _telemetry_ctx,
    flush_telemetry,
    record_perf_event,
    reset_telemetry_context,
    sanitize_error,
    sanitize_url_target,
    set_telemetry_context,
)
from fmu.browser_runtime_js import (
    IN_PAGE_RUNTIME_JS,
    STEALTH_PATCH_JS,
    _FMU_RUNTIME_VERSION,
    _IFRAME_PROBE_JS as _IFRAME_PROBE_JS,
    _UID_BOXES_JS as _UID_BOXES_JS,
)
from fmu.browser_cdp import (
    evaluate_page,
    DEFAULT_MAX_EVAL_CHARS,
    _BROWSER_OPS_ERRORS,
    _CDP_CHAR_KEYS as _CDP_CHAR_KEYS,
    _CDP_SPECIAL_KEYS as _CDP_SPECIAL_KEYS,
    _GROUP_COLORS,
    _HAS_SCHEME_RE,
    _JS_NON_EXPR_STMT_RE as _JS_NON_EXPR_STMT_RE,
    _LINE_UID_RE as _LINE_UID_RE,
    _OCR_LINE_RE,
    _PREVIEW_FILE_LOCK as _PREVIEW_FILE_LOCK,
    _PREVIEW_SEQ as _PREVIEW_SEQ,
    _PlaywrightError,
    _SCREENSHOT_SEQ as _SCREENSHOT_SEQ,
    _SHORTHAND_STEP_VERBS as _SHORTHAND_STEP_VERBS,
    _build_js_eval_candidates as _build_js_eval_candidates,
    _fnv1a32 as _fnv1a32,
    _format_eval_output as _format_eval_output,
    _format_eval_output_with_flag,
    _is_navigation_error,
    _normalize_field_value as _normalize_field_value,
    _normalize_nav_url,
    _normalize_step_aliases as _normalize_step_aliases,
    _normalize_waitfor_timeout_fields as _normalize_waitfor_timeout_fields,
    _parse_cdp_key_spec as _parse_cdp_key_spec,
    _preview_enabled,
    _same_origin_and_path,
    _scan_js_top_level_py as _scan_js_top_level_py,
    _short_menubar_target,
    _url_matches_target,
    _utf16_length as _utf16_length,
    _write_web_preview_b64,
    clear_cdp_focused_input,
    dispatch_cdp_input,
    dispatch_cdp_key,
    dispatch_cdp_humanized_click,
    dispatch_cdp_mouse_click,
    dispatch_cdp_text_keys,
    eval_step_via_cdp,
    focus_cdp_iframe_field,
    normalize_step_dict,
    prep_cdp_iframe_target,
    probe_playwright_iframe,
)
from fmu.ext_bridge import (
    CREATE_OUTCOME_UNKNOWN,
    MAX_CHUNKED_UPLOAD_BYTES as MAX_CHUNKED_UPLOAD_BYTES,
    MAX_INLINE_UPLOAD_BYTES as MAX_INLINE_UPLOAD_BYTES,
    UPLOAD_CHUNK_BYTES as UPLOAD_CHUNK_BYTES,
    UPLOAD_STREAM_CHUNK_BYTES as UPLOAD_STREAM_CHUNK_BYTES,
    ExtensionWebSocketBridge,
    _skip_summary,
    _ExtensionCdpAdapter,
    _ExtensionPageAdapter,
    _recycle_targets,
    _prepare_extension_batch,
    _WS_GUID as _WS_GUID,
    _build_inline_files_payload as _build_inline_files_payload,
)
from fmu.browser_session import (
    BrowserTabSession,
    _ThreadProxy,
    _append_uid_boxes,
)

_RPC_OR_IO_ERRORS: tuple[type[BaseException], ...] = (
    (OSError, RuntimeError, TimeoutError, ValueError, _PlaywrightError)
    if _PlaywrightError is not None
    else (OSError, RuntimeError, TimeoutError, ValueError)
)


def headless_executable(backend: PlatformBackend | None = None) -> str | None:
    paths = (backend or get_platform_backend()).browser_paths
    chrome_bin = (
        paths.find_playwright_headless_shell()
        or paths.find_browser_executable("chrome")
        or paths.find_browser_executable("edge")
    )
    return chrome_bin if chrome_bin and Path(chrome_bin).is_file() else None


def _extract_playwright_driver_pid(pw: Any) -> int | None:
    if pw is None:
        return None
    stop_self = getattr(getattr(pw, "stop", None), "__self__", None)
    candidates = (
        getattr(getattr(getattr(stop_self, "_client", None), "_transport", None), "_proc", None),
        getattr(getattr(getattr(getattr(pw, "_impl_obj", None), "_connection", None), "_transport", None), "_proc", None),
        getattr(getattr(getattr(pw, "_connection", None), "_transport", None), "_proc", None),
    )
    for proc in candidates:
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            return pid
    return None


def _snapshot_pid_tree(
    root_pid: int | None,
    *,
    include_descendants: bool,
    expected_start: int | None = None,
) -> dict[int, int]:
    if not isinstance(root_pid, int) or root_pid <= 0 or root_pid == os.getpid():
        return {}
    root_info = proc_info(root_pid)
    if root_info is None:
        return {}
    if expected_start is not None and root_info.start != expected_start:
        return {}
    snapshot: dict[int, int] = {root_pid: root_info.start}
    if not include_descendants:
        return snapshot
    try:
        out = subprocess.check_output(
            ["ps", "-axo", "pid=,ppid="],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return snapshot
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(pid)
    frontier = [root_pid]
    seen = {root_pid, os.getpid()}
    while frontier:
        parent = frontier.pop(0)
        parent_info = proc_info(parent)
        if parent_info is None or parent_info.start != snapshot[parent]:
            continue
        for child in children.get(parent, ()):
            if child in seen:
                continue
            info = proc_info(child)
            if info is None or info.ppid != parent:
                continue
            seen.add(child)
            snapshot[child] = info.start
            frontier.append(child)
    return snapshot


def _live_matching_pids(snapshot: dict[int, int]) -> list[int]:
    if not snapshot:
        return []
    self_pid = os.getpid()
    root_pid = next(iter(snapshot))
    live: list[int] = []
    for pid, expected_start in snapshot.items():
        if pid == self_pid:
            continue
        current = pid
        valid = False
        while True:
            info = proc_info(current)
            if info is None or info.start != snapshot.get(current):
                break
            parent = info.ppid
            if parent not in snapshot:
                valid = current == root_pid
                break
            parent_info = proc_info(parent)
            if parent_info is None or parent_info.start != snapshot[parent]:
                break
            current = parent
        if valid:
            live.append(pid)
    return live


def _terminate_pid_snapshot(snapshot: dict[int, int], *, grace_s: float = 0.8) -> None:
    live = _live_matching_pids(snapshot)
    if not live:
        return
    for pid in reversed(live):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + max(0.0, float(grace_s))
    while time.monotonic() < deadline:
        live = _live_matching_pids(snapshot)
        if not live:
            return
        time.sleep(0.05)
    for pid in reversed(_live_matching_pids(snapshot)):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _batch_target(req: dict[str, Any]) -> tuple[str, str]:
    agent = str(req.get("agent") or req.get("cursor") or "default").strip() or "default"
    default_tab = "t1" if agent == "default" else f"{agent}:t1"
    return agent, str(req.get("session") or default_tab)


def _required_wait(step: dict[str, Any]) -> bool:
    return isinstance(step, dict) and bool(step.get("required")) and step.get("op") == "waitFor"


def _check_form_result(out: Any) -> None:
    if not isinstance(out, dict):
        raise RuntimeError("Missing form batch result")
    if out.get("errors"):
        raise RuntimeError("Form batch failed: " + "; ".join(map(str, out["errors"])))
    for result in (out, *(out.get("stepResults") or [])):
        if (result.get("error") or result.get("ok") is False or result.get("success") is False
                or result.get("status") in ("error", "failed")):
            raise RuntimeError("Form step failed")


def _upload_files(sess: BrowserTabSession, uid: str, files: Any) -> None:
    items = [files] if isinstance(files, (str, Path)) else files
    paths = [os.path.abspath(os.path.expanduser(str(f))) for f in items]
    selector = f'[data-fmu-upload-uid="{uid}"]'
    try:
        if sess.is_extension:
            _check_form_result(sess._raw_page.set_input_files(selector, paths))
            return
        field = sess._raw_page.query_selector(selector)
        if not field or not field.is_enabled():
            raise RuntimeError("File input is missing or disabled")
        if not all(Path(path).is_file() for path in paths):
            raise RuntimeError("Upload file not found")
        # Keep the original element across change handlers. Some applications
        # consume the attachment and immediately unmount their file picker.
        field.set_input_files(paths)
        accepted = field.evaluate("""async (el, names) => {
            await new Promise(resolve => setTimeout(resolve, 0));
            return !el.isConnected || (!el.matches(":disabled") && el.getAttribute("aria-invalid") !== "true"
                && el.files.length === names.length && names.every((name, i) => el.files[i].name === name));
        }""", [Path(path).name for path in paths])
        if not accepted:
            raise RuntimeError("File input rejected the upload")
    except _RPC_OR_IO_ERRORS as exc:
        raise RuntimeError(f"File operation failed: {exc}") from exc


def _form_target(
    req: dict[str, Any], steps: list[dict[str, Any]], mode: str, session_url: str | None,
) -> dict[str, Any] | None:
    if not steps:
        return None
    origins = {
        normalize_target_origin(source[key])
        for source in (req, *steps)
        for key in FORM_ORIGIN_KEYS
        if key in source
    }
    chrome_id = req.get("chromeTabId")
    documents = {source["formDocument"] for source in (req, *steps) if "formDocument" in source}
    if len(documents) > 1 or (documents and not all(documents)):
        raise ValueError("Invalid or conflicting autofill documents")
    if not origins and not documents and not req.get("_form_tool"):
        # A page form takes precedence over a virtual macro, even if a macro
        # with the same name is registered. Only host-run waits bypass the page.
        page_tools = {_tool_name(s) for s in steps} - {""} - req.get("_guarded_tools", set())
        web_tool = page_tools and (mode != "headless" or normalize_target_origin(req.get("url") or session_url))
        if not web_tool and (not has_form_steps(steps) or (chrome_id is None and mode == "headless")):
            return None
    if req.get("url"):
        origins.add(normalize_target_origin(_normalize_nav_url(req["url"])))
    if None in origins or len(origins) > 1:
        raise ValueError("Invalid or conflicting form target origins")
    target = {"tabId": chrome_id, "origin": next(iter(origins), None)}
    if req.get("windowId") is not None:
        target["windowId"] = int(req["windowId"])
    if documents:
        target["document"] = documents.pop()
        ids = {step["documentId"] for step in steps if "documentId" in step}
        if len(ids) > 1 or (ids and not all(ids)):
            raise ValueError("Invalid or conflicting Chrome document IDs")
        if ids:
            target["documentId"] = ids.pop()
    return target


def _check_guard_budget(steps: list[dict[str, Any]]) -> None:
    """Leave five seconds of the listener window for the response."""
    deadline = listener_deadline.get()
    if deadline is None:
        return
    wait_ms = sum(step_wait_ms(step, guarded=True) for step in steps)
    if time.monotonic() + wait_ms / 1000 + 5 > deadline:
        raise RuntimeError(
            "[WAIT_FAILED] Insufficient listener time for guarded steps. "
            "Set a larger top-level timeout in seconds or split the request."
        )


def _tool_name(step: dict[str, Any]) -> str:
    if isinstance(step, dict) and str(step.get("op") or step.get("action") or "").strip().lower() in ("webmcp", "calltool"):
        return str(step.get("tool") or step.get("name") or step.get("target") or "")
    return ""


def _guarded_macro_steps(macro: dict[str, Any]) -> list[dict[str, Any]]:
    # Previous releases stored shorthand and long-form steps together.
    steps = macro.get("guardedSteps") or macro.get("steps") or []
    normalized = [normalize_step_dict(step) for step in steps]
    return normalized if macro.get("guardedSteps") or any(_required_wait(step) for step in normalized) else []


def _validate_guarded_macro(steps: list[dict[str, Any]]) -> None:
    if any(_tool_name(step) for step in steps):
        raise ValueError("[WAIT_FAILED] guarded macros cannot contain nested tools")
    if any(
        step.get("files") or str(step.get("op") or step.get("action")).strip().lower()
        in ("goto", "navigate", "open", "close", "upload")
        for step in steps
    ):
        raise ValueError("[WAIT_FAILED] guarded macros must stay in one document")


def _confirmed_wait(sess: BrowserTabSession, res: dict[str, Any]) -> dict[str, Any]:
    if is_user_stopped():
        raise RuntimeError(USER_STOPPED_ERROR)
    if res.get("errors"):
        raise RuntimeError("[WAIT_FAILED] " + "; ".join(map(str, res["errors"])))
    values = res.get("rawEvalValues") or []
    result = values[-1] if values and isinstance(values[-1], dict) else {}
    if result.get("waitError"):
        sess._runtime_ensured = False
        raise RuntimeError("[WAIT_FAILED] " + str(result["waitError"]))
    if res.get("didNavigate") or result.get("confirmed") is not True:
        raise RuntimeError("[WAIT_FAILED] required wait interrupted before confirmation")
    return result


@contextmanager
def _tab_request(engine: BrowserEngine) -> Iterator[dict]:
    """Keep the originating claim across split steps and eager handle flushes."""
    targets = _recycle_targets.get()
    if targets is not None:
        yield targets
        return
    targets = {}
    token = _recycle_targets.set(targets)
    try:
        yield targets
    finally:
        _recycle_targets.reset(token)
        for page, (tid, _, _) in targets.items():
            if not page.reuse_error:
                continue
            with engine._state_lock:
                sess = engine._tabs.get(tid)
                if sess is not None and sess._raw_page is page:
                    engine._tabs.pop(tid)
                    engine._tab_last_urls.pop(tid, None)
                    engine._tab_last_titles.pop(tid, None)
                    engine._last_tab_steps.pop(tid, None)
    # Some optional probes consume browser exceptions. A lost claim must
    # still interrupt the request even if there is no further page RPC.
    for page in targets:
        if page.reuse_error:
            raise RuntimeError(page.reuse_error)


class _BatchHalt(Exception):
    """Stop all remaining host and page slices, including a trailing close."""


class BrowserEngine:
    bounds_agents: set[str] | frozenset[str] = frozenset()

    def __init__(self, *, backend: PlatformBackend | None = None) -> None:
        self._backend: PlatformBackend = backend or get_platform_backend()
        self._pw: Any = None
        self._pw_driver_pid: int | None = None
        self._pw_driver_start: int | None = None
        self._raw_browser: Any = None
        self._context: Any = None
        self._is_cdp_chrome: bool = False
        self._headless_empty_since: float | None = None
        self._shutdown_lock = threading.Lock()
        self._shutdown_done: bool = False
        self._tabs: dict[str, BrowserTabSession] = {}
        self._tab_last_urls: dict[str, str] = {}
        self._tab_last_titles: dict[str, str] = {}
        self._last_tab_steps: dict[str, list[dict[str, Any]]] = {}
        self._next_tab_num: int = 1
        self.cursors: dict[str, dict[str, Any]] = {}
        self._agent_colors: dict[str, str] = {}
        self.clients = SessionRegistry()
        self._strict_csp_hosts: set[str] = set()
        self._last_adapter_miss: tuple[str, Path, int] | None = None
        self._mac_engine_inst: Any = None
        self._state_lock = threading.RLock()
        self._sweep_lock = threading.Lock()
        self._added_during_sweep: set[str] = set()
        self._removed_during_sweep: set[str] | None = None
        self._ext_bridge_inst: ExtensionWebSocketBridge | None = None
        self._ext_self_id: str = ""
        self._bridge_lock = threading.Lock()
        self._init_mono: float = time.monotonic()
        self._preview_lock = threading.Lock()
        self._preview_seq: int = 0
        self._preview_timer: threading.Timer | None = None
        self._last_preview_capture_mono: float = 0.0
        self._pending_preview_meta: dict[str, Any] | None = None
        self._on_tabs_pruned: Callable[[], None] | None = None
        self._closed_tabs_lock = threading.Lock()
        self._recorded_reaped_keys: set[tuple[str, int, int]] = set()
        from fmu.headlessify import AutoHeadlessifier

        self.auto_headlessifier = AutoHeadlessifier(bg_fetch_fn=self.bg_fetch, min_hits=2, skip_tier0=True)

        self._cmd_q: queue.Queue[tuple[Callable[[], Any], threading.Event | None, list[Any] | None] | None] = queue.Queue()
        self._worker_tid: int = 0
        self._worker = threading.Thread(target=self._worker_loop, name="fmu-pw-worker", daemon=True)
        self._worker.start()

    def _cancel_pending_preview(self) -> int:
        with self._preview_lock:
            self._preview_seq += 1
            self._pending_preview_meta = None
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
            return self._preview_seq

    def _schedule_async_preview(
        self,
        sess: BrowserTabSession,
        *,
        target: str,
        op: str,
        agent: str = "default",
        cur_info: dict[str, Any] | None = None,
        is_headless: bool = False,
        delay_s: float = 0.035,
    ) -> None:
        if not _preview_enabled() or sess.is_extension:
            return
        cx = int(cur_info["x"]) if cur_info and cur_info.get("x") is not None else None
        cy = int(cur_info["y"]) if cur_info and cur_info.get("y") is not None else None
        cl = str(cur_info.get("label") or cur_info.get("uid") or "") if cur_info else None
        meta = {
            "sess": sess,
            "target": target,
            "op": op,
            "agent": agent,
            "cx": cx,
            "cy": cy,
            "cl": cl,
            "is_headless": is_headless,
        }

        def _arm_timer_locked(wait_s: float) -> None:
            if self._preview_timer is not None:
                return
            seq = self._preview_seq

            def _enqueue_if_current() -> None:
                with self._preview_lock:
                    self._preview_timer = None
                    if seq != self._preview_seq or self._pending_preview_meta is None:
                        return
                    if is_user_stopped() or not _preview_enabled():
                        self._pending_preview_meta = None
                        return
                    if not self._cmd_q.empty():
                        _arm_timer_locked(0.15)
                        return
                self._cmd_q.put((_capture_on_worker, None, None))

            tmr = threading.Timer(max(0.01, wait_s), _enqueue_if_current)
            tmr.daemon = True
            self._preview_timer = tmr
            tmr.start()

        def _capture_on_worker() -> None:
            with self._preview_lock:
                cur = self._pending_preview_meta
                if cur is None:
                    return
                if is_user_stopped() or not _preview_enabled():
                    self._pending_preview_meta = None
                    return
                if not self._cmd_q.empty():
                    _arm_timer_locked(0.15)
                    return
                self._pending_preview_meta = None
            cur_sess = cur["sess"]
            if cur_sess not in self._tabs.values() or not self._is_session_alive(cur_sess):
                return
            p_path = cur_sess.capture_viewport_preview()
            with self._preview_lock:
                self._last_preview_capture_mono = time.monotonic()
            if p_path:
                notify_menubar_status(
                    "frame",
                    surface="web",
                    target=cur["target"],
                    op=cur["op"],
                    agent=cur["agent"],
                    cursor_x=cur["cx"],
                    cursor_y=cur["cy"],
                    cursor_label=cur["cl"],
                    win_w=cur_sess.last_vw,
                    win_h=cur_sess.last_vh,
                    preview_path=p_path,
                    is_headless=cur["is_headless"],
                )

        with self._preview_lock:
            self._pending_preview_meta = meta
            if self._preview_timer is not None:
                return
            elapsed = time.monotonic() - self._last_preview_capture_mono
            wait_s = max(delay_s, 0.50 - elapsed) if self._last_preview_capture_mono > 0 else delay_s
            _arm_timer_locked(wait_s)

    @property
    def _ext_bridge(self) -> ExtensionWebSocketBridge:
        with self._bridge_lock:
            if self._ext_bridge_inst is None:
                self._ext_bridge_inst = ExtensionWebSocketBridge(on_event=self._on_extension_event)
            else:
                self._ext_bridge_inst.on_event = self._on_extension_event
                self._ext_bridge_inst.ensure_preferred_port()
            return self._ext_bridge_inst

    def _prune_chrome_tabs(self, records: list[dict[str, Any]]) -> None:
        keys = {tab_key(r.get("profileId") or "", r["tabId"]) for r in records if r.get("tabId") is not None}
        removed = False
        with self._state_lock:
            if self._removed_during_sweep is not None:
                self._removed_during_sweep.update(keys)
            TabLedger().remove(keys)
            for tid, session in list(self._tabs.items()):
                page = session._raw_page
                if session.is_extension and tab_key(getattr(page, "profile_id", ""), page.chrome_tab_id) in keys:
                    page._closed = True
                    self._tabs.pop(tid)
                    self._tab_last_urls.pop(tid, None)
                    self._tab_last_titles.pop(tid, None)
                    self._last_tab_steps.pop(tid, None)
                    removed = True
        if removed and self._on_tabs_pruned is not None:
            self._on_tabs_pruned()

    def _on_extension_event(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype in ("tabReplaced", "tabClaimed"):
            profile = msg.get("profileId") or ""
            with self._state_lock:
                if mtype == "tabClaimed":
                    TabLedger().sync([msg], incremental=True)
                    new_id = msg["tabId"]
                    owner_str = str(msg.get("owner") or "")
                    if owner_str:
                        for cl in self.clients.live():
                            if cl.owner == owner_str and cl.orca_context:
                                TabLedger().attach_orca(tab_key(profile, new_id), cl.orca_context)
                                break
                else:
                    old_id, new_id = msg["oldTabId"], msg["newTabId"]
                    for session in self._tabs.values():
                        page = session._raw_page
                        if session.is_extension and page.profile_id == profile and page.chrome_tab_id == old_id:
                            page.chrome_tab_id = new_id
                    TabLedger().replace_tab_id(profile, old_id, new_id)
                    if self._removed_during_sweep is not None:
                        self._removed_during_sweep.add(tab_key(profile, old_id))
                if self._removed_during_sweep is not None:
                    self._removed_during_sweep.discard(tab_key(profile, new_id))
                    self._added_during_sweep.add(tab_key(profile, new_id))
            return
        if mtype in ("tabRemoved", "tabCreated"):
            # Creation supersedes the old identity even when the previous
            # browser session never delivered onRemoved.
            self._prune_chrome_tabs([msg])
            return
        if mtype == "tabUserTouched":
            raw_tid = msg.get("tabId")
            if raw_tid is None:
                return
            try:
                chrome_tid = int(raw_tid)
            except (TypeError, ValueError):
                return
            reason = str(msg.get("reason") or "user-touched")
            TabLedger().user_touch(
                tab_key(msg.get("profileId") or "", chrome_tid),
                msg.get("touchKind") or ("" if reason == "activated" else "human"),
                int(msg.get("userTouchedAt") or 0),
                int(msg.get("keepExpiresAt") or 0),
            )
            with self._state_lock:
                for s_v in list(self._tabs.values()):
                    if (s_v.is_extension and getattr(s_v._raw_page, "chrome_tab_id", None) == chrome_tid
                            and getattr(s_v._raw_page, "profile_id", "") == (msg.get("profileId") or "")):
                        s_v.keep = True
                        if not s_v.keep_reason:
                            s_v.keep_reason = reason
            return
        if mtype == "tabUserUnmuted":
            raw_tid = msg.get("tabId")
            if raw_tid is None:
                return
            try:
                chrome_tid = int(raw_tid)
            except (TypeError, ValueError):
                return
            with self._state_lock:
                for s_v in list(self._tabs.values()):
                    if (s_v.is_extension and getattr(s_v._raw_page, "chrome_tab_id", None) == chrome_tid
                            and getattr(s_v._raw_page, "profile_id", "") == (msg.get("profileId") or "")):
                        s_v.allow_audio = True
            return
        if mtype == "tabsReaped":
            tabs = msg.get("tabs")
            if isinstance(tabs, list) and tabs:
                self._record_closed_tabs(tabs)
                self._prune_chrome_tabs(tabs)
            return
        if mtype == "jsonEndpointHint":
            u = str(msg.get("url") or "")
            if u:
                page_u = str(msg.get("pageUrl") or "")
                chrome_tid = msg.get("tabId")
                if not page_u and chrome_tid is not None:
                    for s in list(self._tabs.values()):
                        if s.is_extension and getattr(s._raw_page, "chrome_tab_id", None) == chrome_tid:
                            page_u = str(s.last_url or "")
                            break
                verb = str(msg.get("method") or "GET").upper()
                if msg.get("requestBody") is not None or verb == "POST":
                    self.auto_headlessifier.enqueue_exchange(
                        {
                            "url": u,
                            "method": verb,
                            "status": int(msg.get("status") or 200),
                            "mime_type": str(msg.get("mimeType") or "application/json"),
                            "request_body": msg.get("requestBody"),
                            "response_json": msg.get("responseJson"),
                        },
                        page_url=page_u,
                    )
                else:
                    self.auto_headlessifier.on_json_endpoint_hint(
                        u,
                        method=verb,
                        status=int(msg.get("status") or 200),
                        mime_type=str(msg.get("mimeType") or "application/json"),
                        page_url=page_u,
                    )
            return
        if mtype == "networkCapture":
            chrome_tid = msg.get("tabId")
            entry = msg.get("entry")
            if chrome_tid is None or not isinstance(entry, dict):
                return
            for s in list(self._tabs.values()):
                if s.is_extension and getattr(s._raw_page, "chrome_tab_id", None) == chrome_tid:
                    with s._net_capture_lock:
                        if len(s._net_capture_records) < 300:
                            stamped = dict(entry)
                            stamped.setdefault("action_seq", s._net_action_seq)
                            s._net_capture_records.append(stamped)
                    break
            return
        if mtype == "tabDiagnostic":
            chrome_tid = msg.get("tabId")
            entry = msg.get("entry")
            if chrome_tid is None or not isinstance(entry, dict):
                return
            for s in list(self._tabs.values()):
                if s.is_extension and getattr(s._raw_page, "chrome_tab_id", None) == chrome_tid:
                    s.record_diagnostic(
                        str(entry.get("kind") or "console.error"),
                        str(entry.get("message") or ""),
                        url=str(entry.get("url") or ""),
                        status=int(entry["status"]) if entry.get("status") is not None else None,
                    )
                    break
            return
        if mtype != "screencastFrame":
            return
        chrome_tid = msg.get("tabId")
        profile_id = msg.get("profileId") or ""
        matched_sess: BrowserTabSession | None = None
        with self._state_lock:
            for s in list(self._tabs.values()):
                if (
                    s.is_extension
                    and getattr(s._raw_page, "chrome_tab_id", None) == chrome_tid
                    and getattr(s._raw_page, "profile_id", "") == profile_id
                ):
                    matched_sess = s
                    break
        if matched_sess is None:
            return  # Late frames from detached/unowned tabs must not replace the preview.
        b64_data = msg.get("data")
        if not isinstance(b64_data, str) or len(b64_data) < 64:
            return
        p_path = _write_web_preview_b64(b64_data)
        if not p_path:
            return
        vw = int(msg.get("vw") or matched_sess.last_vw or 1280)
        vh = int(msg.get("vh") or matched_sess.last_vh or 800)
        matched_sess.last_preview_path = p_path
        if vw > 80:
            matched_sess.last_vw = vw
        if vh > 60:
            matched_sess.last_vh = vh
        target_label = _short_menubar_target(matched_sess.last_url)
        agent_label = getattr(matched_sess, "group_name", None) or getattr(matched_sess, "preview_agent", None) or "Agent"
        notify_menubar_status(
            "frame",
            surface="web",
            target=target_label,
            agent=agent_label,
            preview_path=p_path,
            win_w=vw,
            win_h=vh,
            is_headless=False,
        )

    def _apply_inline_preview(
        self,
        sess: BrowserTabSession,
        preview_dict: Any,
        url_hint: str | None = None,
        push_frame: bool = True,
    ) -> str | None:
        if not isinstance(preview_dict, dict):
            return sess.last_preview_path
        b64_data = preview_dict.get("jpeg") or preview_dict.get("data")
        p_path = _write_web_preview_b64(b64_data if isinstance(b64_data, str) else None)
        if not p_path:
            return sess.last_preview_path
        sess.last_preview_path = p_path
        vw = int(preview_dict.get("vw") or sess.last_vw or 1280)
        vh = int(preview_dict.get("vh") or sess.last_vh or 800)
        if vw > 80:
            sess.last_vw = vw
        if vh > 60:
            sess.last_vh = vh
        if push_frame:
            notify_menubar_status(
                "frame",
                surface="web",
                target=_short_menubar_target(url_hint or sess.last_url),
                agent=getattr(sess, "group_name", None) or getattr(sess, "preview_agent", None) or "Agent",
                preview_path=p_path,
                win_w=vw,
                win_h=vh,
                is_headless=False,
            )
        return p_path

    def ensure_bridge(self) -> ExtensionWebSocketBridge:
        return self._ext_bridge

    @property
    def bridge_port(self) -> int:
        return self._ext_bridge.port

    @property
    def extension_connected(self) -> bool:
        return self._ext_bridge.is_connected()

    def get_bridge_status(self) -> dict[str, Any]:
        return self._ext_bridge.get_status()

    @staticmethod
    def _macros_dir() -> Path:
        custom = os.environ.get("FMU_MACROS_DIR", "").strip()
        if custom:
            base = Path(custom).expanduser()
        else:
            fmu_home = os.environ.get("FMU_HOME", "").strip()
            home_dir = Path(fmu_home).expanduser() if fmu_home else (Path.home() / ".fmu")
            base = home_dir / "macros"
        base.mkdir(parents=True, exist_ok=True)
        return base

    @staticmethod
    def _domain_from_url(url: str | None) -> str:
        if not url or url in ("*", "global", "about:blank"):
            return "global"
        raw = str(url).strip()
        if "://" not in raw:
            raw = "http://" + raw
        try:
            parsed = urlparse(raw)
            host = (parsed.hostname or "global").lower()
            return re.sub(r"[^a-z0-9._-]", "_", host) or "global"
        except ValueError:
            return "global"

    @staticmethod
    def _is_external_url(url: str | None) -> bool:
        if not url:
            return False
        raw = str(url).strip()
        if raw in ("about:blank", "*"):
            return False
        if not _HAS_SCHEME_RE.match(raw) and "." in raw and " " not in raw:
            raw = _normalize_nav_url(raw)
        if not raw.startswith(("http://", "https://")):
            return False
        try:
            host = (urlparse(raw).hostname or "").lower()
        except ValueError:
            return False
        if not host or host in ("localhost", "127.0.0.1", "::1", "example.com", "www.example.com"):
            return False
        return True

    def _record_tab_steps(self, tab_id: str, steps: list[dict[str, Any]]) -> None:
        recorded = self._last_tab_steps.setdefault(tab_id, [])
        recorded.extend(steps)
        if len(recorded) > 40:
            # Preserve an overflow marker if truncating would orphan guarded actions.
            guard = next((step for step in recorded[:-40] if _required_wait(step)), None)
            del recorded[:-40]
            if guard:
                recorded.insert(0, guard)

    def save_macro(
        self,
        name: str,
        steps: list[dict[str, Any]] | None = None,
        domain: str | None = None,
        description: str = "",
        tab_id: str | None = None,
    ) -> dict[str, Any]:
        return self._run_sync(lambda: self._save_macro_inner(name, steps, domain, description, tab_id))

    def _save_macro_inner(
        self,
        name: str,
        steps: list[dict[str, Any]] | None = None,
        domain: str | None = None,
        description: str = "",
        tab_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Macro name is required")
        target_tid = tab_id or "t1"
        if steps is None:
            recorded = self._last_tab_steps.get(target_tid) or []
            if not recorded and self._last_tab_steps:
                recorded = next(iter(self._last_tab_steps.values()), [])
            if len(recorded) > 40:
                raise ValueError("[WAIT_FAILED] too many guarded steps to record safely")
            steps = list(recorded)
        if not steps:
            raise ValueError(f"No steps provided or recorded for macro '{clean_name}'")

        normalized = _guarded_macro_steps({"steps": steps})
        guarded = bool(normalized)
        if guarded:
            _validate_guarded_macro(normalized)
        elif self._tool_guards(steps)[0]:
            raise ValueError("[WAIT_FAILED] cannot nest guarded tools")
        if not domain:
            ref_url = self._tab_last_urls.get(target_tid)
            if not ref_url and self._tab_last_urls:
                ref_url = next(iter(self._tab_last_urls.values()), "global")
            domain_key = self._domain_from_url(ref_url)
        else:
            domain_key = self._domain_from_url(domain)

        macro_file = self._macros_dir() / f"{domain_key}.json"
        existing: dict[str, Any] = {}
        if macro_file.is_file():
            try:
                existing = json.loads(macro_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, ValueError):
                existing = {}
        entry = {
            "name": clean_name,
            "domain": domain_key,
            "description": str(description or f"Auto-synthesized Virtual WebMCP macro ({len(steps)} steps)"),
            # A page-only or older macro executor cannot safely run this sequence.
            ("guardedSteps" if guarded else "steps"): normalized if guarded else list(steps),
            "updatedAt": round(time.time(), 3),
        }
        existing[clean_name] = entry
        macro_file.write_text(json.dumps(existing, indent=2), encoding="utf-8")

        for sess in list(self._tabs.values()):
            if self._is_session_alive(sess):
                sess_dom = self._domain_from_url(sess.last_url)
                if domain_key in ("global", sess_dom):
                    try:
                        evaluate_page(
                            sess._raw_page,
                            "tools => window.__fmu && window.__fmu.registerVirtualTools && window.__fmu.registerVirtualTools(tools)",
                            [entry],
                        )
                    except _BROWSER_OPS_ERRORS:
                        pass
        return {**entry, "steps": normalized} if guarded else entry

    def get_macros_for_url(self, url: str | None) -> list[dict[str, Any]]:
        domain_key = self._domain_from_url(url)
        macros_by_name: dict[str, dict[str, Any]] = {}
        mdir = self._macros_dir()
        for key in ("global", domain_key):
            f = mdir / f"{key}.json"
            if f.is_file():
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        for mname, mval in data.items():
                            if isinstance(mval, dict) and (mval.get("steps") or mval.get("guardedSteps")):
                                guarded = _guarded_macro_steps(mval)
                                if guarded:
                                    mval.pop("steps", None)
                                    mval["guardedSteps"] = guarded
                                macros_by_name[mname] = mval
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
        return list(macros_by_name.values())

    def list_macros(self, domain: str | None = None) -> list[dict[str, Any]]:
        mdir = self._macros_dir()
        results: list[dict[str, Any]] = []
        files = [mdir / f"{self._domain_from_url(domain)}.json"] if domain else sorted(mdir.glob("*.json"))
        for f in files:
            if f.is_file():
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        for mval in data.values():
                            if isinstance(mval, dict) and mval.get("name"):
                                results.append(mval)
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
        return results

    def delete_macro(self, name: str, domain: str | None = None) -> bool:
        mdir = self._macros_dir()
        deleted = False
        files = [mdir / f"{self._domain_from_url(domain)}.json"] if domain else sorted(mdir.glob("*.json"))
        for f in files:
            if f.is_file():
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and name in data:
                        data.pop(name, None)
                        f.write_text(json.dumps(data, indent=2), encoding="utf-8")
                        deleted = True
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
        return deleted

    def _get_mac_engine(self) -> Any:
        if self._mac_engine_inst is None:
            from .mac_engine import MacNativeEngine

            self._mac_engine_inst = MacNativeEngine()
        return self._mac_engine_inst

    def _sync_canvas_ocr(
        self,
        sess: BrowserTabSession,
        canvases: list[dict[str, Any]] | None = None,
        *,
        explicit_ocr: bool = False,
    ) -> list[dict[str, Any]]:
        need_images = canvases is None or any(
            isinstance(c, dict) and not c.get("dataUrl") for c in (canvases or [])
        )
        if need_images:
            try:
                sess.ensure_runtime(force=sess.is_extension)
                fetched = evaluate_page(
                    sess._raw_page,
                    "() => (window.__fmu ? (window.__fmu.collectCanvasImages ? window.__fmu.collectCanvasImages() : (window.__fmu.collectSnapshot('', 180, true).canvases || [])) : [])"
                )
                if isinstance(fetched, list) and fetched:
                    canvases = fetched
            except _RPC_OR_IO_ERRORS:
                if canvases is None:
                    canvases = []
        if not canvases or not isinstance(canvases, list):
            return []

        ocr_backend = self._backend.ocr
        tmp_dir = self._backend.browser_paths.temp_dir()
        ocr_items: list[dict[str, Any]] = []
        idx = 1
        for c in canvases:
            data_url = str(c.get("dataUrl") or "")
            png_bytes = b""
            if data_url.startswith("data:image/png;base64,"):
                try:
                    png_bytes = base64.b64decode(data_url.split(",", 1)[1])
                except ValueError:
                    png_bytes = b""
            if not png_bytes:
                continue
            safe_tid = re.sub(r"[^a-zA-Z0-9_-]", "_", sess.tab_id)
            safe_cuid = re.sub(r"[^a-zA-Z0-9_-]", "_", str(c.get("uid") or "c1"))
            tmp_png = tmp_dir / f"fmu-canvas-{safe_tid}-{safe_cuid}.png"
            try:
                tmp_png.parent.mkdir(parents=True, exist_ok=True)
                tmp_png.write_bytes(png_bytes)
                recognized = ocr_backend.recognize_image(
                    str(tmp_png),
                    clip={
                        "x": float(c.get("x", 0)),
                        "y": float(c.get("y", 0)),
                        "w": float(c.get("w", 0)),
                        "h": float(c.get("h", 0)),
                    },
                )
                for item in recognized:
                    ocr_items.append(
                        {
                            "uid": f"@ocr{idx}",
                            "label": str(item.get("label") or ""),
                            "x": int(item.get("x", 0)),
                            "y": int(item.get("y", 0)),
                            "w": int(item.get("w", 0)),
                            "h": int(item.get("h", 0)),
                            "canvasUid": str(c.get("uid") or ""),
                        }
                    )
                    idx += 1
            except NotImplementedError:
                if explicit_ocr:
                    raise
                break
            except _BROWSER_OPS_ERRORS:
                pass
        try:
            evaluate_page(
                sess._raw_page,
                "items => window.__fmu && window.__fmu.registerOcrTargets && window.__fmu.registerOcrTargets(items)",
                ocr_items,
            )
            sess._ocr_populated = True
            sess._last_ocr_items = ocr_items
        except _BROWSER_OPS_ERRORS:
            pass
        return ocr_items

    def _worker_loop(self) -> None:
        self._worker_tid = threading.get_ident()
        while True:
            item = self._cmd_q.get()
            if item is None:
                break
            fn, ev, box = item
            try:
                result, error = fn(), None
            except Exception as exc:
                result, error = None, exc
            if ev is not None and box is not None:
                box.extend((result, error))
                ev.set()

    def _run_sync(self, fn: Callable[[], Any], *, start_timeout: float | None = None) -> Any:
        if threading.get_ident() == self._worker_tid:
            return fn()
        caller_ep = getattr(_telemetry_ctx, "entrypoint", None)
        caller_bid = getattr(_telemetry_ctx, "batch_id", None)
        caller_proj = getattr(_telemetry_ctx, "project", None)
        if caller_ep or caller_bid or caller_proj:
            orig_fn = fn

            def _wrapped_fn() -> Any:
                prev_c = set_telemetry_context(entrypoint=caller_ep, batch_id=caller_bid, project=caller_proj)
                try:
                    return orig_fn()
                finally:
                    reset_telemetry_context(prev_c)

            fn = _wrapped_fn
        ev = threading.Event()
        box: list[Any] = []
        if start_timeout is not None:
            # Optional cleanup must not execute later after we reported it skipped.
            queued = Future()
            job = fn

            def start_if_pending() -> Any:
                return job() if queued.set_running_or_notify_cancel() else None

            fn = start_if_pending
        with self._shutdown_lock:
            if self._shutdown_done:
                raise RuntimeError("Browser engine is shutting down")
            self._cmd_q.put((partial(copy_context().run, fn), ev, box))
        if not ev.wait(start_timeout):
            if queued.cancel():
                return None
            ev.wait()
        if box[1] is not None:
            raise box[1]
        return box[0]

    @property
    def _browser(self) -> Any:
        if self._raw_browser is None:
            return None
        return _ThreadProxy(self, self._raw_browser)

    @_browser.setter
    def _browser(self, val: Any) -> None:
        self._raw_browser = val

    _AUTO_GROUP_SUB_RE = re.compile(r"^(?:cua-[0-9a-f]{6,}|agent-\d+)$")

    @classmethod
    def _group_sub_label(cls, sub: str) -> str:
        parts = [p for p in str(sub or "").split(".") if p and not cls._AUTO_GROUP_SUB_RE.fullmatch(p)]
        return ".".join(parts)

    def group_title(self, agent_id: str) -> str:
        client, sub = self.clients.lookup(agent_id)
        if client is None:
            return "Agent" if agent_id == "default" else f"Agent {agent_id}"
        clean_sub = self._group_sub_label(sub)
        return f"{client.label} · {clean_sub}" if clean_sub else client.label

    def owner_for(self, scoped_id: str | None) -> str:
        client, _ = self.clients.lookup(scoped_id)
        return client.owner if client is not None else ""

    def agent_tag_for(self, scoped_id: str | None) -> str:
        scope = str(scoped_id or "").split(":", 1)[0]
        client, sub = self.clients.lookup(scope)
        if client is not None:
            return sub
        return "" if scope in ("", "default") else scope

    @staticmethod
    def _tag_matches(candidate: str, target_tag: str) -> bool:
        return bool(candidate and target_tag and (candidate == target_tag or candidate.startswith(f"{target_tag}.")))

    def in_scope(self, tab_id: str, scope: str | None) -> bool:
        """True when `tab_id` belongs to the caller's session scope (unscoped callers see every tab)."""
        if not scope:
            return True
        tab_scope = tab_id.split(":", 1)[0] if ":" in tab_id else ""
        return tab_scope == scope or tab_scope.startswith(f"{scope}.")

    def _get_agent_color(self, agent_id: str) -> str:
        client, _ = self.clients.lookup(agent_id)
        if client is not None:
            return client.color
        if agent_id not in self._agent_colors:
            self._agent_colors[agent_id] = _GROUP_COLORS[len(self._agent_colors) % len(_GROUP_COLORS)]
        return self._agent_colors[agent_id]

    def _is_browser_alive(self) -> bool:
        if self._raw_browser is None:
            return False
        if self._worker_tid and threading.get_ident() != self._worker_tid:
            return bool(
                self._run_sync(
                    lambda: self._raw_browser is not None and bool(self._raw_browser.is_connected())
                )
            )
        return bool(self._raw_browser.is_connected())

    def _matches_chrome_filters(
        self, sess: BrowserTabSession, profile: str | None, window_id: int | None,
    ) -> bool:
        if window_id is not None and (not sess.is_extension or sess._raw_page.window_id != window_id):
            return False
        if not profile:
            return True
        if not sess.is_extension:
            return False
        if profile == sess._raw_page.profile_id:
            return True
        owner = self._ext_bridge._resolve_client_for_profile(profile)
        return owner is not None and owner.profile_id == sess._raw_page.profile_id

    def _check_chrome_target(
        self, sess: BrowserTabSession, chrome_tab_id: int | None, profile: str | None = None,
        window_id: int | None = None, reuse_url: str | None = None,
    ) -> None:
        if chrome_tab_id is not None and (not sess.is_extension or sess._raw_page.chrome_tab_id != chrome_tab_id):
            raise ValueError(f"Session {sess.tab_id} does not match chromeTabId={chrome_tab_id}")
        if not self._matches_chrome_filters(sess, profile, window_id):
            raise ValueError(f"Session {sess.tab_id} does not match Chrome profile={profile}, windowId={window_id}")
        if reuse_url and reuse_url != "about:blank":
            origin = normalize_target_origin(_normalize_nav_url(reuse_url))
            live_url = self.get_live_tab_url(sess.tab_id) if sess.tab_id in self._tabs else sess.last_url
            if origin and not _url_matches_target(live_url, reuse_url):
                if origin != normalize_target_origin(live_url):
                    raise ValueError("Requested Chrome tab has a different origin")
                raise ValueError("Requested Chrome tab has a different URL path")

    def _is_session_alive(self, sess: BrowserTabSession, *, check_remote: bool = False) -> bool:
        try:
            if sess.is_extension:
                local_ok = self._ext_bridge.is_connected() and not bool(sess._raw_page.is_closed())
                if not local_ok or not check_remote:
                    return local_ok
                return self._verify_extension_tab_alive(sess)
            if self._worker_tid and threading.get_ident() != self._worker_tid:
                return bool(
                    self._run_sync(
                        lambda: self._is_browser_alive() and not bool(sess._raw_page.is_closed())
                    )
                )
            return self._is_browser_alive() and not bool(sess._raw_page.is_closed())
        except Exception:
            return False

    def _verify_extension_tab_alive(self, sess: BrowserTabSession) -> bool:
        ctid = getattr(sess._raw_page, "chrome_tab_id", None)
        if ctid is None or not self._ext_bridge.is_connected():
            return False
        alive = False
        try:
            info = self._ext_bridge.call_rpc(
                "getTabInfo",
                {"tabId": int(ctid)},
                timeout=2.0,
                check_stopped=False,
            )
            alive = isinstance(info, dict) and bool(info.get("found"))
        except Exception as exc:
            if "Unknown extension RPC method" in str(exc):
                try:
                    info = self._ext_bridge.call_rpc(
                        "getTab",
                        {"chromeTabId": int(ctid), "allowMissing": True, "focusEmulation": False},
                        timeout=2.0,
                        check_stopped=False,
                    )
                    alive = (
                        isinstance(info, dict)
                        and bool(info.get("found"))
                        and int(info.get("tabId") or 0) == int(ctid)
                    )
                except _BROWSER_OPS_ERRORS:
                    alive = False
            else:
                alive = False
        if not alive:
            try:
                sess._raw_page._closed = True
            except Exception:
                pass
            with self._state_lock:
                self._tabs.pop(sess.tab_id, None)
        return alive

    def _sync_headless_empty_state(self, now: float | None = None) -> None:
        with self._state_lock:
            if (
                self._raw_browser is None
                or self._is_cdp_chrome
                or any(not sess.is_extension for sess in self._tabs.values())
            ):
                self._headless_empty_since = None
            elif self._headless_empty_since is None:
                self._headless_empty_since = time.time() if now is None else float(now)

    def _force_kill_pw_tree(self, *, grace_s: float = 0.5) -> None:
        driver_pid = self._pw_driver_pid
        expected_start = self._pw_driver_start
        if not isinstance(driver_pid, int) or not isinstance(expected_start, int):
            return
        snapshot = _snapshot_pid_tree(
            driver_pid,
            include_descendants=not self._is_cdp_chrome,
            expected_start=expected_start,
        )
        _terminate_pid_snapshot(snapshot, grace_s=grace_s)

    def _evict_dead_browser(self) -> None:
        if self._worker_tid and threading.get_ident() != self._worker_tid:
            self._run_sync(self._evict_dead_browser)
            return
        driver_pid = self._pw_driver_pid
        expected_start = self._pw_driver_start
        is_cdp = self._is_cdp_chrome
        if not isinstance(driver_pid, int) or not isinstance(expected_start, int):
            pid_snapshot = {}
        else:
            pid_snapshot = _snapshot_pid_tree(
                driver_pid,
                include_descendants=not is_cdp,
                expected_start=expected_start,
            )
        # Playwright teardown is independent of extension reconnects.
        with self._state_lock:
            for tid, sess in list(self._tabs.items()):
                if not sess.is_extension:
                    del self._tabs[tid]
            self._headless_empty_since = None
        self._context = None
        try:
            if self._raw_browser:
                self._raw_browser.close()
        except _BROWSER_OPS_ERRORS:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except _BROWSER_OPS_ERRORS:
            pass
        self._raw_browser = None
        self._pw = None
        self._pw_driver_pid = None
        self._pw_driver_start = None
        self._is_cdp_chrome = False
        _terminate_pid_snapshot(pid_snapshot)

    def _find_chrome_devtools_ws(self) -> str | None:
        # Never read ~/Library/Application Support/Google/Chrome/DevToolsActivePort:
        # Chrome 136+/144+ pops up a focus-stealing modal ("Allow remote debugging?")
        # on every new incoming WebSocket connection to the default user profile.
        cdp_url = os.environ.get("FMU_CDP_URL", "").strip()
        return cdp_url if cdp_url else None

    def _ensure_browser(self, mode: str = "chrome") -> Any:
        return self._run_sync(lambda: self._ensure_browser_inner(mode))

    def _ensure_browser_inner(self, mode: str = "chrome") -> Any:
        if self._raw_browser is not None:
            if self._is_browser_alive():
                return self._raw_browser
            self._evict_dead_browser()

        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._pw_driver_pid = _extract_playwright_driver_pid(self._pw)
        driver_info = proc_info(self._pw_driver_pid) if self._pw_driver_pid is not None else None
        self._pw_driver_start = driver_info.start if driver_info is not None else None
        try:
            if mode == "chrome":
                ws_url = self._find_chrome_devtools_ws()
                if ws_url:
                    try:
                        self._raw_browser = self._pw.chromium.connect_over_cdp(ws_url, timeout=1500)
                        self._context = (
                            self._raw_browser.contexts[0]
                            if self._raw_browser.contexts
                            else self._raw_browser.new_context()
                        )
                        self._is_cdp_chrome = True
                        self._headless_empty_since = None
                        return self._raw_browser
                    except _BROWSER_OPS_ERRORS:
                        pass
            chrome_bin = headless_executable(self._backend)
            launch_kwargs: dict[str, Any] = {
                "headless": True,
                "args": [
                    "--disable-background-timer-throttling",
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                    "--silent-debugger-extension-api",
                    "--mute-audio",
                ],
            }
            if chrome_bin:
                launch_kwargs["executable_path"] = chrome_bin
            self._raw_browser = self._pw.chromium.launch(**launch_kwargs)
            self._context = self._raw_browser.new_context(viewport={"width": 1280, "height": 800})
            self._context.add_init_script(STEALTH_PATCH_JS)
            self._is_cdp_chrome = False
            self._sync_headless_empty_state()
            return self._raw_browser
        except BaseException:
            self._evict_dead_browser()
            raise

    def _try_assign_chrome_tab_group(self, page_url: str, session_name: str, color: str = "blue") -> None:
        if not self._is_cdp_chrome or not self._raw_browser:
            return
        try:
            b_cdp = self._raw_browser.new_browser_cdp_session()
            targets = b_cdp.send("Target.getTargets").get("targetInfos", [])
            sw = next(
                (
                    t
                    for t in targets
                    if t.get("type") == "service_worker"
                    and str(t.get("url", "")).startswith("chrome-extension://")
                ),
                None,
            )
            if sw:
                attached = b_cdp.send(
                    "Target.attachToTarget", {"targetId": sw["targetId"], "flatten": True}
                )
                sid = attached.get("sessionId")
                if sid:
                    expr = (
                        "(async () => {"
                        "  if (!chrome?.tabGroups || !chrome?.tabs) return false;"
                        f"  const tabs = await chrome.tabs.query({{url: {json.dumps(page_url)}}});"
                        "  if (!tabs.length) return false;"
                        "  const tid = tabs[tabs.length - 1].id;"
                        f"  const gs = await chrome.tabGroups.query({{title: {json.dumps(session_name)}}});"
                        "  if (gs.length) { await chrome.tabs.group({tabIds: [tid], groupId: gs[0].id}); }"
                        "  else {"
                        "    const gid = await chrome.tabs.group({tabIds: [tid]});"
                        f"    await chrome.tabGroups.update(gid, {{title: {json.dumps(session_name)}, color: {json.dumps(color)}, collapsed: false}});"
                        "  }"
                        "  return true;"
                        "})()"
                    )
                    b_cdp.send(
                        "Runtime.evaluate",
                        {"expression": expr, "awaitPromise": True},
                    )
            b_cdp.detach()
        except _BROWSER_OPS_ERRORS:
            pass

    def _can_run_direct_mv3(self, *, mode: str = "chrome", tab_id: str | None = None) -> bool:
        if mode == "headless":
            return False
        if tab_id:
            with self._state_lock:
                existing = self._tabs.get(tab_id)
            if existing is not None:
                return bool(existing.is_extension)
        if os.environ.get("FMU_USE_EXTENSION", "1") == "0":
            return False
        if self._ext_bridge_inst is not None and self._ext_bridge.is_connected() and not self._find_chrome_devtools_ws():
            return True
        return False

    def create_tab(
        self,
        url: str = "about:blank",
        mode: str = "chrome",
        session_name: str = "Agent",
        tab_id: str | None = None,
        group_color: str = "blue",
        window: str | None = None,
        window_id: int | None = None,
        chrome_tab_id: int | None = None,
        reuse_existing: bool = False,
        require_extension: bool = False,
    ) -> BrowserTabSession:
        def fn():
            return self._create_tab_inner(
                url,
                mode,
                session_name,
                tab_id,
                group_color,
                window=window,
                window_id=window_id,
                chrome_tab_id=chrome_tab_id,
                reuse_existing=reuse_existing,
                require_extension=require_extension,
            )

        if self._can_run_direct_mv3(mode=mode, tab_id=tab_id):
            return fn()
        return self._run_sync(fn)

    def _extension_diagnostic_error(self) -> str:
        bridge = self._ext_bridge
        port_note = ""
        if bridge.port_fallback_reason:
            connected = bridge.daemon_bridge_status()
            if connected is None:
                owner = "an unidentified listener"
            else:
                owner = f"the FMU runtime daemon (extension connected={str(connected).lower()})"
            port_note = (
                f" (port {bridge.preferred_port} held by {owner}, local fallback port {bridge.port}, "
                f"{bridge.port_fallback_reason})"
            )
        cold_note = ""
        cold_waited = float(getattr(self._ext_bridge, "_last_cold_wait_s", 0.0) or 0.0)
        if cold_waited > 0:
            cold_note = f" (waited {cold_waited:.1f}s for cold-start reconnect)"
        return (
            f"MV3 extension not connected on ws://127.0.0.1:{bridge.preferred_port}/ext{port_note}{cold_note}; "
            "run `fmu extension install` to load ~/.fmu/extension in Chrome or pass mode='headless'"
        )

    def _should_use_extension_bridge(
        self,
        mode: str,
        require_extension: bool = False,
        url: str | None = None,
        window: str | None = None,
        window_id: int | None = None,
        chrome_tab_id: int | None = None,
        reuse_existing: bool = False,
        reattach: bool = False,
    ) -> bool:
        explicit_ext = (
            mode == "extension"
            or require_extension
            or chrome_tab_id is not None
        )
        if mode == "headless" and not explicit_ext:
            return False
        use_ext_env = os.environ.get("FMU_USE_EXTENSION", "1") != "0"
        must_use_ext = explicit_ext or (
            mode == "chrome"
            and use_ext_env
            and not self._find_chrome_devtools_ws()
            and (
                self._is_external_url(url)
                or window is not None
                or window_id is not None
                or reuse_existing
            )
        )
        if must_use_ext:
            if not self._ext_bridge.is_connected():
                recent_conn = (
                    hasattr(self._ext_bridge, "had_recent_connection")
                    and self._ext_bridge.had_recent_connection(30.0)
                )
                self._ext_bridge.wait_connected_if_cold(
                    fallback_timeout=1.8 if recent_conn else 0.35
                )
            if not self._ext_bridge.is_connected():
                raise RuntimeError(self._extension_diagnostic_error())
            return True
        if (
            reattach
            and mode == "chrome"
            and use_ext_env
            and self._ext_bridge_inst is not None
            and not self._ext_bridge.is_connected()
        ):
            self._ext_bridge.wait_connected_if_cold(fallback_timeout=0.45)
        if not use_ext_env or self._ext_bridge_inst is None or not self._ext_bridge.is_connected():
            return False
        return True

    def _create_tab_inner(
        self,
        url: str = "about:blank",
        mode: str = "chrome",
        session_name: str = "Agent",
        tab_id: str | None = None,
        group_color: str = "blue",
        window: str | None = None,
        window_id: int | None = None,
        chrome_tab_id: int | None = None,
        reuse_existing: bool = False,
        require_extension: bool = False,
        reattach: bool = False,
        schedule_preview: bool = True,
        initial_batch_req: dict[str, Any] | None = None,
        ephemeral: bool = False,
        keep: bool = False,
        keep_reason: str = "",
        recycle: bool = True,
        allow_audio: bool | None = None,
        profile: str | None = None,
        reuse_url: str | None = None,
    ) -> BrowserTabSession:
        self._cancel_pending_preview()
        with self._state_lock:
            if tab_id:
                tid = tab_id
            else:
                while f"t{self._next_tab_num}" in self._tabs:
                    self._next_tab_num += 1
                tid = f"t{self._next_tab_num}"
                self._next_tab_num += 1
            effective_url = url or self._tab_last_urls.get(tid) or "about:blank"
        must_use_ext = (
            mode == "extension"
            or require_extension
            or chrome_tab_id is not None
            or (
                mode == "chrome"
                and os.environ.get("FMU_USE_EXTENSION", "1") != "0"
                and not self._find_chrome_devtools_ws()
                and (
                    self._is_external_url(effective_url)
                    or window is not None
                    or window_id is not None
                    or reuse_existing
                )
            )
        )
        if tid in self._tabs:
            sess = self._tabs[tid]
            self._check_chrome_target(
                sess, chrome_tab_id, profile, window_id,
                reuse_url if reuse_url is not None else (url if reuse_existing else None),
            )
            if (
                self._is_session_alive(sess)
                and (not must_use_ext or sess.is_extension)
                and not (mode == "headless" and sess.is_extension)
            ):
                if (
                    url
                    and url != "about:blank"
                    and sess._raw_page.url != url
                    and not (reuse_existing and _url_matches_target(sess._raw_page.url, url))
                ):
                    norm_u = _normalize_nav_url(url)
                    if sess._raw_page.url != norm_u:
                        sess._raw_page.goto(norm_u, wait_until="domcontentloaded", timeout=15000)
                        sess.last_url = str(getattr(sess._raw_page, "url", "") or norm_u)
                        self._tab_last_urls[tid] = sess.last_url
                        sess._focus_emulated = False
                        sess._runtime_ensured = False
                        sess._ocr_checked = False
                        sess._ocr_populated = False
                        sess.enable_background_focus_emulation()
                        sess.ensure_runtime()
                sess.touch()
                if keep:
                    sess.keep = True
                    sess.keep_reason = keep_reason or sess.keep_reason or "handoff"
                if ephemeral:
                    sess.ephemeral = True
                if allow_audio is True and not sess.allow_audio:
                    self._set_tab_muted_inner(tid, muted=False)
                elif allow_audio is not None:
                    sess.allow_audio = bool(allow_audio)
                return sess
            self._tabs.pop(tid, None)

        if self._should_use_extension_bridge(
            mode,
            require_extension=require_extension,
            url=effective_url,
            window=window,
            window_id=window_id,
            chrome_tab_id=chrome_tab_id,
            reuse_existing=reuse_existing,
            reattach=reattach,
        ):
            try:
                rpc_params: dict[str, Any] = {
                    "url": effective_url,
                    "sessionId": tid,
                    "sessionName": session_name,
                    "color": group_color,
                    "owner": self.owner_for(tid),
                    "agent": self.agent_tag_for(tid),
                    "skipPreview": not _preview_enabled(),
                    "recycle": bool(recycle),
                }
                if ephemeral:
                    rpc_params["ephemeral"] = True
                if keep:
                    rpc_params["keep"] = True
                    if keep_reason:
                        rpc_params["keepReason"] = str(keep_reason)
                if allow_audio is not None:
                    rpc_params["allowAudio"] = bool(allow_audio)
                if window:
                    rpc_params["window"] = str(window)
                if window_id is not None:
                    rpc_params["windowId"] = int(window_id)
                if profile:
                    rpc_params["profile"] = str(profile)
                if chrome_tab_id is not None:
                    rpc_params["chromeTabId"] = int(chrome_tab_id)
                if reuse_existing:
                    rpc_params["reuseExisting"] = True
                if reattach:
                    rpc_params["reattach"] = True
                record_open = chrome_tab_id is None and not reuse_existing and not reattach
                if record_open and recycle:
                    rpc_params["deferRecycleBinding"] = True
                create_timeout = 15.0
                # Verify the returned Chrome ID before sending any explicit-tab steps.
                if isinstance(initial_batch_req, dict) and chrome_tab_id is None:
                    b_req, step_wait_s = _prepare_extension_batch(initial_batch_req)
                    if effective_url and effective_url != "about:blank":
                        b_req["intendedUrl"] = _normalize_nav_url(effective_url)
                    b_req.setdefault("defaultCaptchaHandoff", True)
                    b_req.setdefault("captchaSolverAvailable", self._captcha_solver_available(agent_vision=True))
                    rpc_params["batchReq"] = b_req
                    rpc_params["runtimeVersion"] = _FMU_RUNTIME_VERSION
                    if self._ext_bridge.needs_runtime_js(
                        tab_id=chrome_tab_id, window_id=window_id, runtime_version=_FMU_RUNTIME_VERSION
                    ):
                        rpc_params["runtimeJs"] = IN_PAGE_RUNTIME_JS
                    create_timeout = max(24.0, step_wait_s + 20.0)
                t_create_rpc0 = time.perf_counter()
                ext_res = self._ext_bridge.call_rpc("createBrowserTab", rpc_params, timeout=create_timeout)
                create_rpc_ms = (time.perf_counter() - t_create_rpc0) * 1000.0
                if chrome_tab_id is not None and ext_res.get("tabId") != chrome_tab_id:
                    raise RuntimeError(f"Chrome attachment does not match chromeTabId={chrome_tab_id}")
                ext_chrome_tid = int(ext_res["tabId"])
                chrome_win_id = ext_res.get("windowId")
                if window_id is not None and chrome_win_id != window_id:
                    raise ValueError("Chrome tab does not match windowId")
                actual_url = str(ext_res.get("url") or effective_url)
                actual_title = str(ext_res.get("title") or "")
                self._next_tab_num += 1
                sess_holder: list[BrowserTabSession] = []

                def _handle_ext_preview(prev_obj: dict[str, Any], u_hint: str) -> None:
                    if sess_holder:
                        self._apply_inline_preview(sess_holder[0], prev_obj, url_hint=u_hint, push_frame=True)

                ext_page = _ExtensionPageAdapter(
                    self._ext_bridge,
                    ext_chrome_tid,
                    initial_url=actual_url,
                    initial_title=actual_title,
                    window_id=int(chrome_win_id) if chrome_win_id is not None else None,
                    on_preview=_handle_ext_preview,
                    profile_id=str(ext_res.get("profileId") or ""),
                )
                ext_cdp = _ExtensionCdpAdapter(ext_page)
                sess = BrowserTabSession(
                    engine=self,
                    tab_id=tid,
                    page=ext_page,
                    cdp_session=ext_cdp,
                    group_name=session_name,
                    group_color=group_color,
                    last_url=actual_url,
                    last_title=actual_title,
                    is_extension=True,
                )
                if effective_url and effective_url != "about:blank":
                    sess._intended_url = _normalize_nav_url(effective_url)
                sess.ephemeral = bool(ephemeral)
                sess.keep = bool(keep)
                sess.keep_reason = str(keep_reason or ("handoff" if keep else ""))
                sess.allow_audio = bool(allow_audio) if allow_audio is not None else False
                sess_holder.append(sess)
                if chrome_tab_id is not None:
                    self._check_chrome_target(
                        sess, chrome_tab_id, profile, window_id,
                        reuse_url if reuse_url is not None else (url if reuse_existing else None),
                    )
                if record_open and not ext_res.get("reused"):
                    from fmu.request import orca_context_var

                    orca_ctx = orca_context_var.get()
                    if not orca_ctx and rpc_params.get("owner"):
                        for cl in self.clients.live():
                            if cl.owner == rpc_params["owner"] and cl.orca_context:
                                orca_ctx = cl.orca_context
                                break
                    accepted = False
                    try:
                        self.record_ledger_tab(
                            ext_chrome_tid,
                            profile_id=ext_page.profile_id,
                            owner=rpc_params["owner"],
                            window_id=chrome_win_id,
                            session_id=rpc_params["agent"],
                            url=actual_url,
                            keep=bool(keep),
                            group_title=session_name,
                            orca=orca_ctx,
                            recycled=bool(ext_res.get("recycled")),
                        )
                        accepted = True
                    finally:
                        if token := ext_res.get("recycleToken"):
                            try:
                                receipt = self._ext_bridge.call_rpc(
                                    "finishTabRecycle",
                                    {"tabId": ext_chrome_tid, "token": token, "accepted": accepted},
                                    client_id=ext_res["recycleClient"],
                                    timeout=4.0,
                                )
                            except (KeyError, OSError, RuntimeError) as exc:
                                raise RuntimeError("Tab reuse interrupted during binding confirmation") from exc
                            if accepted and not receipt.get("bound"):
                                raise RuntimeError("Tab reuse interrupted before binding")
                elif ext_res.get("reused"):
                    from fmu.request import orca_context_var

                    orca_ctx = orca_context_var.get()
                    if not orca_ctx and rpc_params.get("owner"):
                        for cl in self.clients.live():
                            if cl.owner == rpc_params["owner"] and cl.orca_context:
                                orca_ctx = cl.orca_context
                                break
                    if orca_ctx:
                        TabLedger().attach_orca(tab_key(ext_page.profile_id, ext_chrome_tid), orca_ctx)
                targets = _recycle_targets.get()
                if targets is not None and ext_res.get("recycleGuard"):
                    targets[ext_page] = (tid, ext_res["recycleClient"], ext_res["recycleGuard"])
                with self._state_lock:
                    if tab_id:
                        self._next_tab_num += 1
                    if ext_res.get("recycled"):
                        for old_tid, old_sess in list(self._tabs.items()):
                            if (
                                old_tid != tid
                                and old_sess.is_extension
                                and getattr(old_sess._raw_page, "chrome_tab_id", None) == ext_chrome_tid
                                and old_sess._raw_page.profile_id == ext_page.profile_id
                            ):
                                self._tabs.pop(old_tid, None)
                                self._tab_last_urls.pop(old_tid, None)
                                self._tab_last_titles.pop(old_tid, None)
                    self._tabs[tid] = sess
                    self._tab_last_urls[tid] = actual_url
                    if actual_title:
                        self._tab_last_titles[tid] = actual_title
                if isinstance(ext_res.get("preview"), dict):
                    self._apply_inline_preview(sess, ext_res["preview"], url_hint=actual_url, push_frame=True)
                if isinstance(ext_res.get("batchResult"), dict):
                    sess._prefetched_batch = (ext_res["batchResult"], create_rpc_ms)
                elif rpc_params.get("batchReq", {}).get("formTarget"):
                    sess._prefetched_batch_error = ext_res.get("batchError") or "Missing form batch result"
                elif ext_res.get("batchError") and "No runtimeJs available" not in ext_res["batchError"]:
                    sess._prefetched_batch_error = ext_res["batchError"]
                sess.ensure_runtime()
                return sess
            except _RPC_OR_IO_ERRORS as exc:
                if (
                    str(exc).startswith(("Tab reuse interrupted", CREATE_OUTCOME_UNKNOWN))
                    or USER_STOPPED_ERROR in str(exc) or is_user_stopped() or must_use_ext
                    or (initial_batch_req and initial_batch_req.get("formTarget"))
                ):
                    raise

        def _create_pw_session() -> BrowserTabSession:
            self._ensure_browser_inner(mode=mode)
            if tab_id:
                with self._state_lock:
                    self._next_tab_num += 1
            if self._is_cdp_chrome and self._raw_browser is not None:
                # Playwright new_page activates a visible browser tab. CDP's
                # background flag creates a target without raising its window.
                browser_cdp = self._raw_browser.new_browser_cdp_session()
                try:
                    with self._context.expect_page(timeout=10000) as page_event:
                        browser_cdp.send("Target.createTarget", {"url": "about:blank", "background": True})
                    page = page_event.value
                finally:
                    try:
                        browser_cdp.detach()
                    except _PlaywrightError:
                        pass
            else:
                page = self._context.new_page()
            cdp = self._context.new_cdp_session(page)
            norm_eff_url = _normalize_nav_url(effective_url) if effective_url and effective_url != "about:blank" else "about:blank"
            pw_sess = BrowserTabSession(
                engine=self,
                tab_id=tid,
                page=page,
                cdp_session=cdp,
                group_name=session_name,
                group_color=group_color,
                last_url=norm_eff_url,
                is_extension=False,
            )
            pw_sess.ephemeral = bool(ephemeral)
            pw_sess.keep = bool(keep)
            pw_sess.keep_reason = str(keep_reason or ("handoff" if keep else ""))
            pw_sess.enable_background_focus_emulation()
            pw_sess.start_playwright_screencast()
            with self._state_lock:
                self._tabs[tid] = pw_sess
                self._headless_empty_since = None

            if norm_eff_url and norm_eff_url != "about:blank":
                page.goto(norm_eff_url, wait_until="domcontentloaded", timeout=15000)
                pw_sess.last_url = page.url or norm_eff_url
                with self._state_lock:
                    self._tab_last_urls[tid] = pw_sess.last_url
                self._try_assign_chrome_tab_group(page.url, session_name, color=group_color)
                if schedule_preview:
                    self._schedule_async_preview(
                        pw_sess,
                        target=_short_menubar_target(page.url),
                        op="goto",
                        cur_info=None,
                        is_headless=(not self._is_cdp_chrome),
                    )
            pw_sess.ensure_runtime()
            policy = get_tab_cleanup_policy()
            if policy.get("mode") != "off":
                self._reap_headless_tabs_inner(policy=policy, exclude_tid=tid, cap_only=True)
            return pw_sess

        if threading.get_ident() != self._worker_tid:
            return self._run_sync(_create_pw_session)
        return _create_pw_session()

    def attach_existing_tab(
        self,
        *,
        tab_id: str | None = None,
        chrome_tab_id: int | None = None,
        profile: str | None = None,
        url_pattern: str | None = None,
        window: str | None = None,
        window_id: int | None = None,
        session_name: str | None = None,
        group_color: str = "blue",
        scope: str | None = None,
    ) -> BrowserTabSession | None:
        def fn():
            return self._attach_existing_tab_inner(
                tab_id=tab_id,
                chrome_tab_id=chrome_tab_id,
                profile=profile,
                url_pattern=url_pattern,
                window=window,
                window_id=window_id,
                session_name=session_name,
                group_color=group_color,
                scope=scope,
            )

        if self._can_run_direct_mv3(tab_id=tab_id):
            return fn()
        return self._run_sync(fn)

    def _attach_existing_tab_inner(
        self,
        *,
        tab_id: str | None = None,
        chrome_tab_id: int | None = None,
        profile: str | None = None,
        url_pattern: str | None = None,
        window: str | None = None,
        window_id: int | None = None,
        session_name: str | None = None,
        group_color: str = "blue",
        scope: str | None = None,
    ) -> BrowserTabSession | None:
        if chrome_tab_id is not None and not profile:
            target_ctid = int(chrome_tab_id)
            match: BrowserTabSession | None = None
            stale_removed = False
            for existing_tid, existing in list(self._tabs.items()):
                if (
                    existing.is_extension
                    and getattr(existing._raw_page, "chrome_tab_id", None) == target_ctid
                    and self._matches_chrome_filters(existing, None, window_id)
                ):
                    if not self._is_session_alive(existing, check_remote=True):
                        with self._state_lock:
                            self._tabs.pop(existing_tid, None)
                        stale_removed = True
                        continue
                    if match is None:
                        match = existing
                    elif match._raw_page.profile_id != existing._raw_page.profile_id:
                        raise ValueError(f"ambiguous chromeTabId={chrome_tab_id}. Specify a profile.")
            if match is not None:
                return match
            if stale_removed and self._ext_bridge.is_connected():
                return None
        if os.environ.get("FMU_USE_EXTENSION", "1") == "0":
            return None
        if not self._ext_bridge.is_connected():
            if chrome_tab_id is not None or self._ext_bridge_inst is not None:
                self._ext_bridge.wait_connected_if_cold(fallback_timeout=0.25)
        if not self._ext_bridge.is_connected():
            if chrome_tab_id is not None:
                raise RuntimeError(self._extension_diagnostic_error())
            return None

        rpc_params: dict[str, Any] = {
            "allowMissing": True,
            "skipPreview": not _preview_enabled(),
        }
        if chrome_tab_id is not None:
            rpc_params["chromeTabId"] = int(chrome_tab_id)
        if profile:
            rpc_params["profile"] = profile
        if url_pattern:
            rpc_params["urlPattern"] = str(url_pattern)
        if window:
            rpc_params["window"] = str(window)
        if window_id is not None:
            rpc_params["windowId"] = int(window_id)
        if session_name:
            rpc_params["sessionName"] = str(session_name)
        owner = self.owner_for(scope or tab_id)
        if owner:
            rpc_params["owner"] = owner
        agent_tag = self.agent_tag_for(scope or tab_id)
        if agent_tag:
            rpc_params["agent"] = agent_tag

        try:
            ext_res = self._ext_bridge.call_rpc("getTab", rpc_params, timeout=4.0)
        except _RPC_OR_IO_ERRORS:
            if chrome_tab_id is not None:
                raise
            return None

        if not isinstance(ext_res, dict) or not ext_res.get("found") or not ext_res.get("tabId"):
            if chrome_tab_id is not None and window_id is not None:
                raise ValueError("Chrome tab not found in requested windowId")
            return None

        matched_chrome_tid = int(ext_res["tabId"])
        if chrome_tab_id is not None and matched_chrome_tid != chrome_tab_id:
            raise RuntimeError(f"Chrome attachment does not match chromeTabId={chrome_tab_id}")
        actual_url = str(ext_res.get("url") or "about:blank")
        actual_title = str(ext_res.get("title") or "")
        chrome_win_id = ext_res.get("windowId")
        if window_id is not None and chrome_win_id != window_id:
            raise ValueError("Chrome tab does not match windowId")

        for existing in list(self._tabs.values()):
            if (
                existing.is_extension
                and self._is_session_alive(existing)
                and getattr(existing._raw_page, "chrome_tab_id", None) == matched_chrome_tid
                and existing._raw_page.profile_id == str(ext_res.get("profileId") or "")
            ):
                if actual_url:
                    existing.last_url = actual_url
                    existing._raw_page.url = actual_url
                    self._tab_last_urls[existing.tab_id] = actual_url
                if actual_title:
                    existing.last_title = actual_title
                    existing._raw_page.title = actual_title
                    self._tab_last_titles[existing.tab_id] = actual_title
                return existing

        prefix = f"{scope}:" if scope and self.clients.lookup(scope)[0] is not None else ""
        with self._state_lock:
            if tab_id:
                tid = tab_id
            else:
                while f"{prefix}t{self._next_tab_num}" in self._tabs:
                    self._next_tab_num += 1
                tid = f"{prefix}t{self._next_tab_num}"
            self._next_tab_num += 1
        eff_group = str(ext_res.get("groupTitle") or session_name or self.group_title(scope or "default"))
        sess_holder: list[BrowserTabSession] = []

        def _handle_ext_preview(prev_obj: dict[str, Any], u_hint: str) -> None:
            if sess_holder:
                self._apply_inline_preview(sess_holder[0], prev_obj, url_hint=u_hint, push_frame=True)

        ext_page = _ExtensionPageAdapter(
            self._ext_bridge,
            matched_chrome_tid,
            initial_url=actual_url,
            initial_title=actual_title,
            window_id=int(chrome_win_id) if chrome_win_id is not None else None,
            on_preview=_handle_ext_preview,
            profile_id=str(ext_res.get("profileId") or ""),
        )
        ext_cdp = _ExtensionCdpAdapter(ext_page)
        sess = BrowserTabSession(
            engine=self,
            tab_id=tid,
            page=ext_page,
            cdp_session=ext_cdp,
            group_name=eff_group,
            group_color=group_color,
            last_url=actual_url,
            last_title=actual_title,
            is_extension=True,
        )
        sess_holder.append(sess)
        with self._state_lock:
            self._tabs[tid] = sess
            self._tab_last_urls[tid] = actual_url
            if actual_title:
                self._tab_last_titles[tid] = actual_title
        if isinstance(ext_res.get("preview"), dict):
            self._apply_inline_preview(sess, ext_res["preview"], url_hint=actual_url, push_frame=True)
        return sess

    def _refresh_live_tab_meta(self, tab_id: str) -> tuple[str, str]:
        sess = self._tabs.get(tab_id)
        if sess is None or not self._is_session_alive(sess):
            return (
                self._tab_last_urls.get(tab_id, ""),
                self._tab_last_titles.get(tab_id, ""),
            )
        if sess.is_extension:
            ctid = getattr(sess._raw_page, "chrome_tab_id", None)
            if ctid is not None and self._ext_bridge is not None and self._ext_bridge.is_connected():
                info: Any = None
                try:
                    info = sess._raw_page._rpc(
                        "getTabInfo",
                        {},
                        timeout=2.0,
                        check_stopped=False,
                    )
                except _RPC_OR_IO_ERRORS as exc:
                    if "Unknown extension RPC method" in str(exc):
                        try:
                            info = sess._raw_page._rpc(
                                "getTab",
                                {"chromeTabId": int(ctid), "allowMissing": True, "focusEmulation": False},
                                timeout=2.0,
                                check_stopped=False,
                            )
                        except _BROWSER_OPS_ERRORS:
                            info = None
                if isinstance(info, dict) and info.get("found"):
                    live_u = str(info.get("url") or "")
                    live_t = str(info.get("title") or "")
                    if live_u:
                        sess.last_url = live_u
                        sess._raw_page.url = live_u
                        self._tab_last_urls[tab_id] = live_u
                    if "title" in info:
                        sess.last_title = live_t
                        sess._raw_page.title = live_t
                        self._tab_last_titles[tab_id] = live_t
                    return (
                        live_u or sess.last_url or self._tab_last_urls.get(tab_id, ""),
                        live_t if "title" in info else (sess.last_title or self._tab_last_titles.get(tab_id, "")),
                    )
            raw_u = getattr(sess._raw_page, "url", None)
            raw_t = getattr(sess._raw_page, "title", None)
            u_str = raw_u if isinstance(raw_u, str) and raw_u else (sess.last_url or self._tab_last_urls.get(tab_id, ""))
            t_str = raw_t if isinstance(raw_t, str) and raw_t else (sess.last_title or self._tab_last_titles.get(tab_id, ""))
            return u_str, t_str

        if self._pw is not None and self._worker.is_alive() and hasattr(sess._raw_page, "wait_for_timeout"):
            try:
                def _probe_pw() -> tuple[str, str]:
                    sess._raw_page.wait_for_timeout(0)
                    u_now = str(getattr(sess._raw_page, "url", "") or "")
                    try:
                        t_now = str(sess._raw_page.title() or "")
                    except _RPC_OR_IO_ERRORS:
                        t_now = str(sess.last_title or "")
                    return u_now, t_now

                live_u, live_t = self._run_sync(_probe_pw)
                if live_u:
                    sess.last_url = live_u
                    self._tab_last_urls[tab_id] = live_u
                if live_t or not sess.last_title:
                    sess.last_title = live_t
                    self._tab_last_titles[tab_id] = live_t
                return (
                    live_u or sess.last_url or self._tab_last_urls.get(tab_id, ""),
                    live_t or sess.last_title or self._tab_last_titles.get(tab_id, ""),
                )
            except _BROWSER_OPS_ERRORS:
                pass
        raw_u = getattr(sess._raw_page, "url", None)
        u_str = raw_u if isinstance(raw_u, str) and raw_u else (sess.last_url or self._tab_last_urls.get(tab_id, ""))
        if u_str and sess.last_url != u_str:
            sess.last_url = u_str
            self._tab_last_urls[tab_id] = u_str
        return u_str, str(sess.last_title or self._tab_last_titles.get(tab_id, ""))

    def get_live_tab_url(self, tab_id: str) -> str:
        return self._refresh_live_tab_meta(tab_id)[0]

    def get_live_tab_title(self, tab_id: str) -> str:
        return self._refresh_live_tab_meta(tab_id)[1]

    def list_tabs(
        self,
        query: str = "",
        *,
        window: str | None = None,
        window_id: int | None = None,
        session_name: str | None = None,
        profile: str | None = None,
        include_internal: bool = False,
        mode: str = "chrome",
        stale: bool = False,
    ) -> str:
        if stale:
            return self._list_stale_tabs_inner(
                query=query,
                window=window,
                window_id=window_id,
                session_name=session_name,
                include_internal=include_internal,
                mode=mode,
            )
        q_low = str(query or "").strip().lower()
        chrome_tid_to_sess: dict[int, str] = {}
        with self._state_lock:
            sessions = list(self._tabs.items())
        for tid_k, s_v in sessions:
            if s_v.is_extension and self._is_session_alive(s_v):
                ctid = getattr(s_v._raw_page, "chrome_tab_id", None)
                if ctid is not None:
                    chrome_tid_to_sess[int(ctid)] = tid_k

        lines: list[str] = []
        ext_used = False
        if mode != "headless" and os.environ.get("FMU_USE_EXTENSION", "1") != "0":
            if not self._ext_bridge.is_connected():
                self._ext_bridge.wait_connected_if_cold(fallback_timeout=0.2)
            if self._ext_bridge.is_connected():
                rpc_p: dict[str, Any] = {"includeInternal": bool(include_internal)}
                if query:
                    rpc_p["query"] = str(query)
                if window:
                    rpc_p["window"] = str(window)
                if window_id is not None:
                    rpc_p["windowId"] = int(window_id)
                if session_name:
                    rpc_p["sessionName"] = str(session_name)
                if profile:
                    rpc_p["profile"] = str(profile)
                try:
                    ext_res = self._ext_bridge.call_rpc("listTabs", rpc_p, timeout=4.0, check_stopped=False)
                    if isinstance(ext_res, dict) and isinstance(ext_res.get("tabs"), list):
                        ext_used = True
                        multi_prof = bool(ext_res.get("multiProfile"))
                        for t in ext_res["tabs"]:
                            if not isinstance(t, dict) or t.get("tabId") is None:
                                continue
                            ctid_i = int(t["tabId"])
                            parts = [f"@tab id={ctid_i}"]
                            if ctid_i in chrome_tid_to_sess:
                                parts.append(f"session={chrome_tid_to_sess[ctid_i]}")
                            if t.get("windowId") is not None:
                                parts.append(f"window={t['windowId']}")
                            if multi_prof:
                                prof_tag = str(t.get("profileLabel") or "") or str(t.get("profileId") or "")[:8]
                                if prof_tag:
                                    parts.append(f"profile={prof_tag}")
                            g_title = str(t.get("groupTitle") or "")
                            if g_title:
                                parts.append(f"group={json.dumps(g_title, ensure_ascii=False)}")
                            if t.get("active"):
                                parts.append("[active]")
                            if t.get("muted"):
                                parts.append("[muted]")
                            elif t.get("audible"):
                                parts.append("[audible]")
                            t_title = str(t.get("title") or "").replace("\n", " ").strip()
                            if len(t_title) > 90:
                                t_title = t_title[:87] + "..."
                            parts.append(json.dumps(t_title, ensure_ascii=False))
                            parts.append(str(t.get("url") or ""))
                            lines.append(" ".join(parts))
                except _BROWSER_OPS_ERRORS:
                    pass

        # Playwright metadata is cached on the session by the owning worker.
        for tid_k, s_v in sessions:
            if s_v.is_extension:
                continue
            u_str = str(s_v.last_url or "")
            t_str = str(s_v.last_title or "")
            if q_low and q_low not in u_str.lower() and q_low not in t_str.lower() and q_low not in tid_k.lower():
                continue
            lines.append(
                f'@tab session={tid_k} bridge="playwright" {json.dumps(t_str, ensure_ascii=False)} {u_str}'
            )

        bridge_label = "mv3" if ext_used else ("playwright" if lines else ("mv3" if self._ext_bridge.is_connected() else "none"))
        header = f'# tabs count={len(lines)} bridge="{bridge_label}"'
        return "\n".join([header] + lines)

    def _require_ext_bridge(self) -> ExtensionWebSocketBridge:
        if os.environ.get("FMU_USE_EXTENSION", "1") == "0":
            raise RuntimeError("MV3 extension bridge disabled (FMU_USE_EXTENSION=0)")
        bridge = self._ext_bridge
        if not bridge.is_connected():
            bridge.wait_connected_if_cold(fallback_timeout=0.35)
        if not bridge.is_connected():
            raise RuntimeError(self._extension_diagnostic_error())
        return bridge

    def _list_extensions_raw(
        self,
        query: str = "",
        *,
        enabled: bool | None = None,
        ext_type: str | None = None,
        window_id: int | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        bridge = self._require_ext_bridge()
        rpc_params: dict[str, Any] = {}
        if window_id is not None:
            rpc_params["windowId"] = int(window_id)
        ext_res = bridge.call_rpc("listExtensions", rpc_params, timeout=4.0, check_stopped=False)
        raw_items = ext_res.get("extensions") if isinstance(ext_res, dict) else None
        if not isinstance(raw_items, list):
            raise RuntimeError(f"Unexpected listExtensions response from MV3 bridge: {ext_res!r}")
        self_id = str(ext_res.get("selfId") or "")
        multi_profile = bool(ext_res.get("multiProfile"))
        if self_id:
            self._ext_self_id = self_id
        q_low = str(query or "").strip().lower()
        type_low = str(ext_type or "").strip().lower()
        items: list[dict[str, Any]] = []
        for ext in raw_items:
            if not isinstance(ext, dict):
                continue
            item: dict[str, Any] = {
                "id": str(ext.get("id") or ""),
                "name": str(ext.get("name") or ""),
                "enabled": bool(ext.get("enabled")),
                "type": str(ext.get("type") or ""),
                "version": str(ext.get("version") or ""),
            }
            if multi_profile:
                if ext.get("windowId") is not None:
                    item["windowId"] = int(ext["windowId"])
                if ext.get("clientId"):
                    item["_clientId"] = str(ext["clientId"])
            if enabled is not None and item["enabled"] is not bool(enabled):
                continue
            if type_low and item["type"].lower() != type_low:
                continue
            if q_low and (
                q_low not in item["id"].lower()
                and q_low not in item["name"].lower()
                and q_low not in item["type"].lower()
                and q_low not in item["version"].lower()
            ):
                continue
            items.append(item)
        items.sort(key=lambda item: (item["name"].lower(), item["id"], int(item.get("windowId") or 0)))
        return items, self_id

    def list_extensions(
        self,
        query: str = "",
        *,
        enabled: bool | None = None,
        ext_type: str | None = None,
        window_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """List installed Chrome extensions via the MV3 bridge's management permission."""
        items, _self_id = self._list_extensions_raw(
            query=query, enabled=enabled, ext_type=ext_type, window_id=window_id
        )
        return [{k: v for k, v in item.items() if k != "_clientId"} for item in items]

    @staticmethod
    def _resolve_extension_target(items: list[dict[str, Any]], needle: str) -> dict[str, Any]:
        low = needle.lower()
        for match_fn in (
            lambda e: e["id"] == needle,
            lambda e: e["id"].lower() == low,
            lambda e: e["name"] == needle,
            lambda e: e["name"].lower() == low,
            lambda e: low in e["name"].lower(),
        ):
            hits = [e for e in items if match_fn(e)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                same_id = len({e["id"] for e in hits}) == 1
                choices = ", ".join(
                    f'{json.dumps(e["name"], ensure_ascii=False)} (id={e["id"]}'
                    + (f', window={e["windowId"]}' if e.get("windowId") is not None else "")
                    + ")"
                    for e in hits[:8]
                )
                hint = (
                    "pass windowId to select a profile"
                    if same_id
                    else "pass the exact extension ID (and windowId if multiple profiles are connected) instead"
                )
                raise RuntimeError(
                    f"Multiple Chrome extensions match {needle!r}: {choices}; {hint}"
                )
        raise RuntimeError(
            f"No Chrome extension found matching {needle!r}; call cua.listExtensions() to see installed extensions"
        )

    def set_extension_enabled(
        self,
        id_or_name: str,
        enabled: bool,
        *,
        window_id: int | None = None,
    ) -> dict[str, Any]:
        """Enable or disable a Chrome extension by unique name or ID, refusing to disable the bridge itself."""
        if not isinstance(enabled, bool):
            raise ValueError("setExtensionEnabled requires a boolean 'enabled' argument")
        needle = str(id_or_name or "").strip()
        if not needle:
            raise ValueError("setExtensionEnabled requires a non-empty extension id or name")

        items, self_id = self._list_extensions_raw(window_id=window_id)
        if not enabled and self_id:
            # Always enforce self-disable refusal even when the bridge extension is installed in multiple profiles
            low = needle.lower()
            self_hits = [
                e for e in items
                if e["id"] == self_id and (e["id"].lower() == low or low in e["name"].lower())
            ]
            if self_hits and all(e["id"] == self_id for e in items if e["id"].lower() == low or low in e["name"].lower()):
                t0 = self_hits[0]
                raise RuntimeError(
                    f"Refusing to disable the active Faster Mac Use bridge extension ({t0['name'] or self_id}, id={self_id})"
                )
        target = self._resolve_extension_target(items, needle)
        if not enabled and self_id and target["id"] == self_id:
            raise RuntimeError(
                f"Refusing to disable the active Faster Mac Use bridge extension ({target['name'] or self_id}, id={self_id})"
            )

        bridge = self._require_ext_bridge()
        rpc_params: dict[str, Any] = {"id": target["id"], "name": target["name"], "enabled": enabled}
        if window_id is not None:
            rpc_params["windowId"] = int(window_id)
        target_client_id = str(target.get("_clientId") or "") or None
        if target_client_id is not None:
            res = bridge.call_rpc(
                "setExtensionEnabled",
                rpc_params,
                timeout=5.0,
                client_id=target_client_id,
            )
        else:
            res = bridge.call_rpc(
                "setExtensionEnabled",
                rpc_params,
                timeout=5.0,
            )
        if not isinstance(res, dict):
            raise RuntimeError(f"Unexpected setExtensionEnabled response from MV3 bridge: {res!r}")
        out: dict[str, Any] = {
            "id": str(res.get("id") or target["id"]),
            "name": str(res.get("name") or target["name"]),
            "enabled": bool(res.get("enabled")) if "enabled" in res else enabled,
            "type": str(res.get("type") or target["type"]),
            "version": str(res.get("version") or target["version"]),
        }
        if target.get("windowId") is not None:
            out["windowId"] = int(target["windowId"])
        elif window_id is not None:
            out["windowId"] = int(window_id)
        return out

    @staticmethod
    def _format_extensions_text(items: list[dict[str, Any]], *, self_id: str = "") -> str:
        lines = [f'# extensions count={len(items)} bridge="mv3"']
        for ext in items:
            parts = [f'@ext id={ext["id"]}']
            if ext.get("windowId") is not None:
                parts.append(f'window={ext["windowId"]}')
            parts.extend(
                [
                    f'enabled={"true" if ext["enabled"] else "false"}',
                    f'type={ext["type"] or "extension"}',
                    f'version={json.dumps(ext["version"], ensure_ascii=False)}',
                ]
            )
            if self_id and ext["id"] == self_id:
                parts.append("[self]")
            parts.append(json.dumps(ext["name"], ensure_ascii=False))
            lines.append(" ".join(parts))
        return "\n".join(lines)

    @staticmethod
    def _format_extension_state_text(ext: dict[str, Any], *, self_id: str = "") -> str:
        parts = [f'# extension id={ext["id"]}']
        if ext.get("windowId") is not None:
            parts.append(f'window={ext["windowId"]}')
        parts.extend(
            [
                f'enabled={"true" if ext["enabled"] else "false"}',
                f'type={ext["type"] or "extension"}',
                f'version={json.dumps(ext["version"], ensure_ascii=False)}',
            ]
        )
        if self_id and ext["id"] == self_id:
            parts.append("[self]")
        parts.append(json.dumps(ext["name"], ensure_ascii=False))
        return " ".join(parts)

    def get_tab(self, tab_id: str | None = None) -> BrowserTabSession:
        return self._run_sync(lambda: self._get_tab_inner(tab_id))

    def _get_tab_inner(self, tab_id: str | None = None) -> BrowserTabSession:
        if tab_id and tab_id in self._tabs and self._is_session_alive(self._tabs[tab_id]):
            return self._tabs[tab_id]
        for tid, sess in list(self._tabs.items()):
            if self._is_session_alive(sess):
                return sess
            self._tabs.pop(tid, None)
        return self._create_tab_inner(self._tab_last_urls.get(tab_id or "t1", "about:blank"), tab_id=tab_id)

    def close_tab(self, tab_id: str, *, force: bool = False) -> str:
        return self._run_sync(lambda: self._close_tab_inner(tab_id, force=force))

    def _close_tab_inner(self, tab_id: str, *, force: bool = False) -> str:
        self._cancel_pending_preview()
        sess = self._tabs.pop(tab_id, None)
        self._tab_last_urls.pop(tab_id, None)
        self._tab_last_titles.pop(tab_id, None)
        if sess is not None:
            try:
                if sess.is_extension:
                    ctid = getattr(sess._raw_page, "chrome_tab_id", None)
                    proof = self._ledger_proof(chrome_ids={int(ctid)}) if ctid is not None else []
                    res = sess._raw_page.close(force=force, ledger_claims=proof)
                    if isinstance(res, dict) and res.get("keptUserTab"):
                        return f"# web tab={tab_id} detached (kept user-opened tab)"
                else:
                    sess._raw_page.close()
            except _BROWSER_OPS_ERRORS:
                pass
            if not sess.is_extension:
                self._sync_headless_empty_state()
        return f"# web tab={tab_id} closed"

    def close_chrome_tab(self, chrome_tab_id: int, *, force: bool = False) -> str:
        return self._run_sync(lambda: self._close_chrome_tab_inner(chrome_tab_id, force=force))

    def _close_chrome_tab_inner(self, chrome_tab_id: int, *, force: bool = False) -> str:
        self._cancel_pending_preview()
        for tid, sess in list(self._tabs.items()):
            if sess.is_extension and getattr(sess._raw_page, "chrome_tab_id", None) == int(chrome_tab_id):
                return self._close_tab_inner(tid, force=force)
        if self._ext_bridge_inst is not None:
            if not self._ext_bridge.is_connected():
                self._ext_bridge.wait_connected_if_cold(fallback_timeout=2.0, max_wait=2.0)
            if self._ext_bridge.is_connected():
                params: dict[str, Any] = {"tabId": int(chrome_tab_id)}
                if force:
                    params["force"] = True
                proof = self._ledger_proof(chrome_ids={int(chrome_tab_id)})
                if proof:
                    params["ledgerClaims"] = proof
                res = self._ext_bridge.call_rpc("closeTab", params, timeout=4.0)
                if isinstance(res, dict) and res.get("keptUserTab"):
                    return f"# web tab={chrome_tab_id} detached (kept user-opened tab)"
        return f"# web tab={chrome_tab_id} closed"

    @staticmethod
    def _ledger_proof(*, chrome_ids: set[int] | None = None, owner: str | None = None) -> list[dict[str, Any]]:
        """Durable-ledger ownership records for explicit closes, so a claim lost on extension reload still counts."""
        rows = [
            e
            for e in TabLedger().entries().values()
            if (chrome_ids is None or e["tab_id"] in chrome_ids) and (not owner or e.get("owner") == owner)
        ]
        return ledger_claims_payload(rows)

    def close_agent_tabs(
        self,
        scope: str | None = None,
        *,
        agent_tag: str | None = None,
        keep_chrome_ids: set[int] | None = None,
        keep_tab_ids: set[str] | None = None,
        only_chrome_ids: set[int] | None = None,
        only_tab_ids: set[str] | None = None,
        force: bool = False,
        include_pinned: bool = False,
        as_json: bool = False,
    ) -> str:
        with self._state_lock:
            sessions = self._tabs.copy()
        self._cancel_pending_preview()
        eff_keep_tabs = set(keep_tab_ids or set())
        eff_keep_chrome = {int(c) for c in (keep_chrome_ids or set())}
        for tid in eff_keep_tabs:
            sess = sessions.get(tid)
            if sess is not None and sess.is_extension:
                ctid = getattr(sess._raw_page, "chrome_tab_id", None)
                if ctid is not None:
                    eff_keep_chrome.add(int(ctid))
        eff_only_tabs = set(only_tab_ids) if only_tab_ids is not None else None
        eff_only_chrome = {int(c) for c in only_chrome_ids} if only_chrome_ids is not None else None
        if eff_only_tabs is not None:
            if eff_only_chrome is None:
                eff_only_chrome = set()
            for tid in eff_only_tabs:
                sess = sessions.get(tid)
                if sess is not None and sess.is_extension:
                    ctid = getattr(sess._raw_page, "chrome_tab_id", None)
                    if ctid is not None:
                        eff_only_chrome.add(int(ctid))
        skipped: list[dict[str, Any]] = []
        closed_chrome = 0
        if self._ext_bridge_inst is not None:
            if not self._ext_bridge.is_connected():
                self._ext_bridge.wait_connected_if_cold(fallback_timeout=2.0, max_wait=2.0)
            if self._ext_bridge.is_connected():
                client = self.clients.by_short(scope) if scope else None
                params: dict[str, Any] = {}
                if client is not None:
                    params["owner"] = client.owner
                    params["groupTitle"] = client.label
                elif scope:
                    owner_val = self.owner_for(scope)
                    if owner_val:
                        params["owner"] = owner_val
                if agent_tag:
                    params["agent"] = str(agent_tag)
                if eff_keep_chrome:
                    params["keepTabIds"] = sorted(eff_keep_chrome)
                if eff_only_chrome is not None:
                    params["tabIds"] = sorted(eff_only_chrome)
                if force:
                    params["force"] = True
                if include_pinned:
                    params["includePinned"] = True
                proof = self._ledger_proof(chrome_ids=eff_only_chrome, owner=params.get("owner"))
                if proof:
                    params["ledgerClaims"] = proof
                res = self._ext_bridge.call_rpc("closeAgentTabs", params, timeout=max(10.0, 4 + 2 * ((len(proof) + 5) // 6)))
                skipped.extend(res.get("skipped") or res.get("protectedTabs") or [])
                closed_chrome = int(res.get("closedCount") or 0)
                closed_recs = res.get("closedTabs") or []
                if isinstance(closed_recs, list) and closed_recs:
                    self._record_closed_tabs(closed_recs)
                    self._prune_chrome_tabs(closed_recs)
            else:
                skipped.append({"reason": "bridge-offline"})
        pages = {
            tid: sess for tid, sess in sessions.items()
            if not sess.is_extension and tid not in eff_keep_tabs
            and (eff_only_tabs is None or tid in eff_only_tabs)
            and self.in_scope(tid, scope)
            and (not agent_tag or self._tag_matches(self.agent_tag_for(tid), str(agent_tag)))
        }

        def close_pages() -> int:
            closed = 0
            for tid, sess in pages.items():
                with self._state_lock:
                    if self._tabs.get(tid) is not sess:
                        continue
                try:
                    sess._raw_page.close()
                except _BROWSER_OPS_ERRORS:
                    skipped.append({"session": tid, "reason": "close-failed"})
                    continue
                closed += 1
                with self._state_lock:
                    if self._tabs.get(tid) is sess:
                        self._tabs.pop(tid)
                        self._tab_last_urls.pop(tid, None)
                        self._tab_last_titles.pop(tid, None)
                        self._last_tab_steps.pop(tid, None)
            return closed

        closed_pages = self._run_sync(close_pages, start_timeout=0.15) if pages else 0
        if closed_pages is None:
            skipped.extend({"session": tid, "reason": "playwright-busy"} for tid in pages)
            closed_pages = 0
        summary = _skip_summary(skipped)
        if as_json:
            return json.dumps({"closedCount": closed_chrome, "playwrightClosed": closed_pages, **summary})
        text = f"# web agent tabs closed chrome={closed_chrome} playwright={closed_pages}"
        # Keep the compact scoped reply for intentional exclusions. The full
        # per-tab report is available via format=json.
        if skipped and (force or any(r["reason"] != "unowned" and r.get("tabId") not in eff_keep_chrome for r in skipped)):
            text += f" skipped={len(skipped)} " + " ".join(f"{k}={v}" for k, v in summary["skippedCounts"].items())
        return text

    def retire_client(self, client: Any, *, idle: bool = False) -> None:
        """Session ended: close its blank agent tabs, collapse its tab groups, and forget its fmu tab handles.

        Idle-pruned clients may come back under the same owner, so only claims untouched since their last activity
        are retired.
        """
        with self._state_lock:
            mine = {tid: sess for tid, sess in self._tabs.items() if self.in_scope(tid, client.short_id)}
        titles = sorted({client.label, *(str(sess.group_name) for sess in mine.values() if sess.group_name)})
        if self._ext_bridge_inst is not None and self._ext_bridge.is_connected():
            params: dict[str, Any] = {"owner": client.owner, "titles": titles}
            if idle:
                params["before"] = int(float(client.last_active) * 1000)
            try:
                self._ext_bridge.call_rpc("retireOwner", params, timeout=6.0)
            except _BROWSER_OPS_ERRORS:
                pass

        def retire(tid: str, sess: BrowserTabSession) -> None:
            if not sess.is_extension:
                if idle and self._is_session_alive(sess):
                    return
                try:
                    sess._raw_page.close()
                except _BROWSER_OPS_ERRORS:
                    pass
            with self._state_lock:
                if self._tabs.get(tid) is sess:
                    self._tabs.pop(tid)
                    self._tab_last_urls.pop(tid, None)
                    self._tab_last_titles.pop(tid, None)
            if not sess.is_extension:
                self._sync_headless_empty_state()

        for tid, sess in mine.items():
            if sess.is_extension:
                retire(tid, sess)
            else:
                self._run_sync(partial(retire, tid, sess))

    def agent_sessions(self) -> list[dict[str, Any]]:
        now = time.time()
        out: list[dict[str, Any]] = []
        with self._state_lock:
            sessions = list(self._tabs.items())
        for client in self.clients.live():
            tabs = [
                sess
                for tid, sess in sessions
                if self.in_scope(tid, client.short_id) and (not sess.is_extension or self._is_session_alive(sess))
            ]
            out.append(
                {
                    "id": client.short_id,
                    "label": client.label,
                    "color": client.color,
                    "harness": client.ident.harness,
                    "tabs": len(tabs),
                    "idleSec": int(now - client.last_active),
                }
            )
        return out

    def active_session_short_ids(self) -> set[str]:
        active: set[str] = set()
        with self._state_lock:
            sessions = list(self._tabs.items())
        for tid, sess in sessions:
            if sess.is_extension and not self._is_session_alive(sess):
                continue
            client, _ = self.clients.lookup(tid)
            if client is not None:
                active.add(client.short_id)
        return active

    @staticmethod
    def _closed_tabs_log_path() -> Path:
        custom = os.environ.get("FMU_CLOSED_TABS_LOG", "").strip()
        p = Path(custom).expanduser() if custom else (Path.home() / ".fmu" / "closed_tabs.jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _record_closed_tabs(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self._closed_tabs_lock:
            to_add: list[dict[str, Any]] = []
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                url = str(rec.get("url") or "").strip()
                if not url or url in ("about:blank", "chrome://newtab", "chrome://newtab/"):
                    continue
                tid_i = int(rec.get("tabId") or 0)
                closed_at = int(rec.get("closedAt") or int(time.time() * 1000))
                profile_id = rec.get("profileId") or ""
                dedup_key = (profile_id, tid_i, closed_at)
                if dedup_key in self._recorded_reaped_keys:
                    continue
                self._recorded_reaped_keys.add(dedup_key)
                if len(self._recorded_reaped_keys) > 256:
                    self._recorded_reaped_keys.clear()
                    self._recorded_reaped_keys.add(dedup_key)
                to_add.append(
                    {
                        "tabId": tid_i,
                        "profileId": profile_id,
                        "url": url,
                        "title": str(rec.get("title") or ""),
                        "groupTitle": str(rec.get("groupTitle") or ""),
                        "bucket": str(rec.get("bucket") or "B"),
                        "reason": str(rec.get("reason") or "reaped"),
                        "closedAt": closed_at,
                    }
                )
            if not to_add:
                return
            self._write_closed_tabs((self._read_closed_tabs() + to_add)[-100:])

    def _read_closed_tabs(self) -> list[dict[str, Any]]:
        try:
            lines = self._closed_tabs_log_path().read_text(encoding="utf-8").splitlines()
            rows = (json.loads(line) for line in lines if line.strip())
            return [r for r in rows if isinstance(r, dict) and r.get("url")]
        except (OSError, ValueError):
            return []

    def _write_closed_tabs(self, items: list[dict[str, Any]]) -> None:
        try:
            self._closed_tabs_log_path().write_text(
                "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items),
                encoding="utf-8",
            )
        except OSError:
            pass

    def list_closed_tabs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._closed_tabs_lock:
            items = self._read_closed_tabs()
        return items[-max(1, int(limit)):][::-1]

    def reopen_last_closed_tab(self, index: int = 0, *, active: bool = True) -> dict[str, Any]:
        with self._closed_tabs_lock:
            items = self._read_closed_tabs()
            if not items:
                return {"ok": False, "error": "No recently closed agent tabs recorded"}
            idx = max(0, int(index))
            if idx >= len(items):
                return {"ok": False, "error": f"Closed tab index {idx} out of range (have {len(items)})"}
            rec = items[-1 - idx]

        bridge = self._require_ext_bridge()
        res = bridge.call_rpc(
            "reopenTab",
            {"url": rec["url"], "groupTitle": rec.get("groupTitle") or "", "active": bool(active),
             "profile": rec.get("profileId") or ""},
            timeout=6.0,
            check_stopped=False,
        )
        with self._closed_tabs_lock:
            # The bridge can report other closures while reopenTab is in flight.
            current = self._read_closed_tabs()
            if rec in current:
                current.remove(rec)
                self._write_closed_tabs(current)
        return {
            "ok": True,
            "tabId": res.get("tabId") if isinstance(res, dict) else None,
            "url": rec["url"],
            "title": rec.get("title") or "",
            "groupTitle": rec.get("groupTitle") or "",
        }

    def set_tab_keep(
        self,
        tab_id: str,
        *,
        keep: bool = True,
        reason: str = "",
        ephemeral: bool | None = None,
    ) -> dict[str, Any]:
        return self._run_sync(
            lambda: self._set_tab_keep_inner(tab_id, keep=keep, reason=reason, ephemeral=ephemeral)
        )

    def _set_tab_keep_inner(
        self,
        tab_id: str,
        *,
        keep: bool = True,
        reason: str = "",
        ephemeral: bool | None = None,
        keep_ttl_sec: int | None = None,
    ) -> dict[str, Any]:
        sess = self._tabs.get(tab_id)
        if sess is None:
            raise RuntimeError(f"Tab '{tab_id}' not found")
        keep_reason = str(reason or "handoff") if keep else ""
        if sess.is_extension:
            params: dict[str, Any] = {"keep": bool(keep), "reason": keep_reason}
            if ephemeral is not None:
                params["ephemeral"] = bool(ephemeral)
            if keep_ttl_sec is not None and keep:
                params["keepTtlSec"] = int(keep_ttl_sec)
            sess._raw_page._rpc("setTabKeep", params, timeout=4.0, check_stopped=False, connected_only=True)
        sess.keep = bool(keep)
        sess.keep_reason = keep_reason
        if ephemeral is not None:
            sess.ephemeral = bool(ephemeral)
        elif keep:
            sess.ephemeral = False
        sess.touch()
        return {
            "ok": True,
            "tabId": tab_id,
            "keep": sess.keep,
            "keepReason": sess.keep_reason,
            "ephemeral": sess.ephemeral,
        }

    def set_tab_muted(
        self,
        tab_id: str,
        *,
        muted: bool = True,
    ) -> dict[str, Any]:
        return self._run_sync(lambda: self._set_tab_muted_inner(tab_id, muted=muted))

    def _set_tab_muted_inner(
        self,
        tab_id: str,
        *,
        muted: bool = True,
    ) -> dict[str, Any]:
        sess = self._tabs.get(tab_id)
        if sess is None:
            raise RuntimeError(f"Tab '{tab_id}' not found")
        effective_muted = bool(muted)
        if sess.is_extension:
            res = sess._raw_page._rpc(
                "setTabMuted", {"muted": effective_muted}, timeout=4.0, check_stopped=False, connected_only=True,
            )
            if isinstance(res, dict) and "muted" in res:
                effective_muted = bool(res["muted"])
        sess.allow_audio = not bool(muted)
        sess.touch()
        return {
            "ok": True,
            "tabId": tab_id,
            "muted": effective_muted,
            "allowAudio": sess.allow_audio,
        }

    def _reap_headless_tabs_inner(
        self,
        *,
        policy: dict[str, Any] | None = None,
        now: float | None = None,
        dry_run: bool = False,
        exclude_tid: str | None = None,
        cap_only: bool = False,
        force_safe_reap: bool = False,
    ) -> dict[str, Any]:
        pol = policy or get_tab_cleanup_policy()
        cur_now = time.time() if now is None else float(now)
        headless_idle_sec = int(pol.get("headlessIdleSec", 900))
        blank_idle_sec = int(pol.get("blankIdleSec", 180))
        max_headless = int(pol.get("maxHeadlessTabs", 8))

        candidates: list[tuple[str, BrowserTabSession, float, str]] = []
        remaining: list[tuple[str, BrowserTabSession, float]] = []
        reaped: list[dict[str, Any]] = []
        kept_entries: list[dict[str, Any]] = []

        for tid, sess in list(self._tabs.items()):
            if sess.is_extension:
                continue
            if not self._is_session_alive(sess):
                if not dry_run:
                    self._tabs.pop(tid, None)
                    self._tab_last_urls.pop(tid, None)
                    self._tab_last_titles.pop(tid, None)
                continue
            idle_s = max(0.0, cur_now - float(getattr(sess, "last_used_at", cur_now)))
            u_str = str(getattr(sess._raw_page, "url", "") or sess.last_url or "about:blank")
            if tid == exclude_tid or sess.keep:
                kept_entries.append(
                    {
                        "tabId": tid,
                        "url": u_str,
                        "title": str(sess.last_title or ""),
                        "idleSec": int(idle_s),
                        "bucket": "C",
                        "reason": sess.keep_reason or ("active" if tid == exclude_tid else "keep"),
                        "action": "keep",
                    }
                )
                continue
            is_blank = (not u_str) or u_str == "about:blank" or bool(sess.ephemeral)
            ttl = blank_idle_sec if is_blank else headless_idle_sec
            if not cap_only and (force_safe_reap or idle_s >= ttl):
                reason = "ephemeral-or-blank" if is_blank else ("manual-safe-sweep" if force_safe_reap and idle_s < ttl else "headless-idle-ttl")
                candidates.append((tid, sess, idle_s, reason))
            else:
                remaining.append((tid, sess, idle_s))

        if max_headless > 0 and len(remaining) > max_headless:
            remaining.sort(key=lambda item: item[2], reverse=True)
            excess = len(remaining) - max_headless
            for tid, sess, idle_s in remaining[:excess]:
                candidates.append((tid, sess, idle_s, "headless-lru-cap"))
            remaining = remaining[excess:]

        for tid, sess, idle_s in remaining:
            u_str = str(getattr(sess._raw_page, "url", "") or sess.last_url or "about:blank")
            kept_entries.append(
                {
                    "tabId": tid,
                    "url": u_str,
                    "title": str(sess.last_title or ""),
                    "idleSec": int(idle_s),
                    "bucket": "A" if (u_str == "about:blank" or sess.ephemeral) else "B",
                    "reason": "headless-tab",
                    "action": "keep",
                }
            )

        for tid, sess, idle_s, reason in candidates:
            u_str = str(getattr(sess._raw_page, "url", "") or sess.last_url or "about:blank")
            rec = {
                "tabId": tid,
                "url": u_str,
                "title": str(sess.last_title or ""),
                "idleSec": int(idle_s),
                "bucket": "A" if (u_str == "about:blank" or sess.ephemeral) else "B",
                "reason": reason,
                "action": "would-reap" if dry_run else "reaped",
            }
            if not dry_run:
                if not sess._exec_lock.acquire(blocking=False):
                    kept_entries.append({**rec, "bucket": "C", "reason": "in-flight", "action": "keep"})
                    continue
                try:
                    try:
                        sess._raw_page.close()
                    except _BROWSER_OPS_ERRORS:
                        pass
                    self._tabs.pop(tid, None)
                    self._tab_last_urls.pop(tid, None)
                    self._tab_last_titles.pop(tid, None)
                    self._last_tab_steps.pop(tid, None)
                finally:
                    sess._exec_lock.release()
            reaped.append(rec)

        browser_closed = False
        no_headless_tabs = not any(not s.is_extension for s in self._tabs.values())
        if not dry_run and self._raw_browser is not None and not self._is_cdp_chrome and no_headless_tabs:
            should_close = bool(reaped) or bool(force_safe_reap)
            if not should_close and not cap_only:
                with self._state_lock:
                    if self._headless_empty_since is None:
                        self._headless_empty_since = cur_now
                    empty_idle_s = max(0.0, cur_now - self._headless_empty_since)
                should_close = empty_idle_s >= blank_idle_sec
            if should_close:
                self._evict_dead_browser()
                browser_closed = True
        elif not no_headless_tabs:
            with self._state_lock:
                self._headless_empty_since = None

        if not dry_run and reaped and self._on_tabs_pruned is not None:
            self._on_tabs_pruned()

        return {
            "reapedCount": len(reaped),
            "reapedTabs": reaped,
            "keptTabs": kept_entries,
            "browserClosed": browser_closed,
        }

    def reap_headless_tabs(
        self,
        *,
        policy: dict[str, Any] | None = None,
        now: float | None = None,
        dry_run: bool = False,
        force_safe_reap: bool = False,
    ) -> dict[str, Any]:
        return self._run_sync(
            lambda: self._reap_headless_tabs_inner(
                policy=policy,
                now=now,
                dry_run=dry_run,
                force_safe_reap=force_safe_reap,
            )
        )

    def sweep_tabs(
        self,
        *,
        dry_run: bool = False,
        mode: str | None = None,
        force_safe_reap: bool = False,
        now_ms: int | None = None,
        policy_override: dict[str, Any] | None = None,
        live_tabs: list[dict[str, Any]] | None = None,
        keep_chrome_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        override = dict(policy_override or {})
        if mode is not None:
            override["mode"] = mode
        policy = get_tab_cleanup_policy(override if override else None)
        cur_now_s = (float(now_ms) / 1000.0) if now_ms is not None else time.time()

        headless_res = {"reapedCount": 0, "reapedTabs": [], "keptTabs": [], "browserClosed": False}
        with self._state_lock:
            has_headless = any(not sess.is_extension for sess in self._tabs.values())
            has_idle_headless_browser = self._raw_browser is not None and not self._is_cdp_chrome
        if (has_headless or has_idle_headless_browser) and (policy["mode"] != "off" or force_safe_reap):
            result = self._run_sync(
                partial(self._reap_headless_tabs_inner, policy=policy, now=cur_now_s, dry_run=dry_run,
                        force_safe_reap=force_safe_reap),
                start_timeout=0.15,
            )
            if result is None:
                headless_res["skipped"] = [{"reason": "playwright-busy"}]
            else:
                headless_res = result

        chrome_res: dict[str, Any] | None = None
        if os.environ.get("FMU_USE_EXTENSION", "1") != "0" and self._ext_bridge_inst is not None and self._ext_bridge.is_connected():
            rpc_params: dict[str, Any] = {
                "dryRun": bool(dry_run),
                "forceSafeReap": bool(force_safe_reap),
                "policy": policy,
                "ownerActivity": self.clients.owner_activity_ms(),
            }
            if mode is not None:
                rpc_params["mode"] = mode
            if now_ms is not None:
                rpc_params["nowMs"] = int(now_ms)
            if keep_chrome_ids:
                rpc_params["keepTabIds"] = sorted(keep_chrome_ids)
            # Removals can arrive on the bridge thread while Chrome is building a pre-close snapshot.
            with self._sweep_lock:
                with self._state_lock:
                    self._removed_during_sweep = set()
                    self._added_during_sweep.clear()
                try:
                    count = len(TabLedger().entries())
                    timeout = max(15.0, 4 + 7 * ((count + 5) // 6))
                    raw_res = self._ext_bridge.call_rpc("sweepTabs", rpc_params, timeout=timeout, check_stopped=False)
                    if isinstance(raw_res, dict):
                        chrome_res = raw_res
                        reaped_list = raw_res.get("reapedTabs") or []
                        if not dry_run and isinstance(reaped_list, list) and reaped_list:
                            self._record_closed_tabs(reaped_list)
                            self._prune_chrome_tabs(reaped_list)
                        profiles = raw_res.pop("sweptProfiles", None)
                        if (not dry_run or live_tabs is not None) and isinstance(raw_res.get("tabs"), list):
                            current = self._sync_tab_ledger(raw_res["tabs"], now=cur_now_s, profiles=profiles)
                            if live_tabs is not None:
                                live_tabs.extend(current)
                except _BROWSER_OPS_ERRORS as exc:
                    chrome_res = {"error": str(exc)}
                finally:
                    with self._state_lock:
                        self._removed_during_sweep = None
                        self._added_during_sweep.clear()
        elif not dry_run:
            TabLedger().sync([], now=cur_now_s, swept_profiles=[])
        return {
            "mode": "safe-reap" if force_safe_reap else policy["mode"],
            "dryRun": bool(dry_run),
            "policy": policy,
            "chrome": chrome_res,
            "headless": headless_res,
        }

    def _sync_tab_ledger(
        self, tabs: list[dict[str, Any]], *, now: float, profiles: list[str] | None
    ) -> list[dict[str, Any]]:
        """Plan from surviving tabs without overwriting the original sweep's rows and counts."""
        ledger = TabLedger()

        def sync(
            rows: list[dict[str, Any]], swept: list[str] | None
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            with self._state_lock:
                removed = self._removed_during_sweep
                if removed:
                    rows = [t for t in rows if tab_key(t.get("profileId") or "", t["tabId"]) not in removed]
                return rows, ledger.sync(rows, now=now, swept_profiles=swept, added=self._added_during_sweep)

        tabs, restore = sync(tabs, profiles)
        if not restore:
            return tabs
        try:
            res = self._ext_bridge.call_rpc(
                "restoreTabClaims", {"claims": ledger_claims_payload(restore)}, timeout=6.0, check_stopped=False
            )
            ledger.remove({
                tab_key(r.get("profileId") or "", r["tabId"]) for r in (res or {}).get("skipped", [])
                if r["reason"] in ("missing", "replaced", "unverified", "origin-changed", "window-changed", "already-claimed")
            })
            if not (res or {}).get("restored"):
                return tabs
            # Restore can pick up a user activation that the ledger never saw.
            fresh = self._ext_bridge.call_rpc(
                "sweepTabs", {"dryRun": True, "mode": "off", "nowMs": int(now * 1000)}, timeout=10.0, check_stopped=False
            )
        except _BROWSER_OPS_ERRORS:
            return tabs
        refreshed = fresh.get("sweptProfiles")
        current, _ = sync(fresh["tabs"], refreshed)
        # Retain previously opened tabs from a profile that failed only the refresh.
        # The extension checks their claims again before closing.
        if refreshed is not None:
            current = current + [t for t in tabs if (t.get("profileId") or "") not in refreshed]
        return current

    def record_ledger_tab(
        self,
        chrome_tab_id: int,
        *,
        profile_id: str,
        owner: str,
        window_id: Any,
        session_id: str,
        url: str,
        keep: bool,
        group_title: str | None = None,
        orca: dict[str, Any] | None = None,
        recycled: bool = False,
    ) -> None:
        try:
            TabLedger().record(
                int(chrome_tab_id),
                profile_id=profile_id,
                owner=owner,
                window_id=int(window_id) if window_id is not None else None,
                session_id=session_id,
                url=url,
                keep_open=bool(keep),
                group_title=group_title,
                orca=orca,
                recycled=recycled,
            )
        except OSError:
            pass

    def reap_agent_tabs(
        self,
        rows: list[dict[str, Any]],
        *,
        reason: str,
        dry_run: bool = False,
        allow_protected_pages: bool = False,
    ) -> dict[str, Any]:
        """Close ledger rows through the extension, which re-verifies FMU ownership and every safety guard first."""
        if not rows:
            return {"reapedTabs": [], "skipped": []}
        if self._ext_bridge_inst is None or not self._ext_bridge.is_connected():
            return {"reapedTabs": [], "skipped": [{"tabId": int(r["tab_id"]), "reason": "bridge-offline"} for r in rows]}
        params: dict[str, Any] = {
            "reason": reason,
            "dryRun": bool(dry_run),
            **({"allowProtectedPages": True} if allow_protected_pages else {}),
            "tabs": [
                {
                    "profileId": r.get("profile_id") or "",
                    "tabId": int(r["tab_id"]),
                    "owner": r.get("owner") or "",
                    "urlOrigin": r.get("url_origin") or "",
                    "windowId": r.get("window_id"),
                    "lastUsedAt": round(float(r.get("last_used_at") or 0) * 1000),
                    **({"releaseKeep": True} if r.get("release_keep") else {}),
                    **({"releaseTouchAt": r["user_touched_at"]} if r.get("release_touch") else {}),
                }
                for r in rows
            ],
        }
        timeout = max(15.0, 4 + 7 * ((len(rows) + 5) // 6))
        res = self._ext_bridge.call_rpc("reapAgentTabs", params, timeout=timeout, check_stopped=False)
        reaped = [r for r in (res or {}).get("reapedTabs") or [] if isinstance(r, dict)]
        if reaped and not dry_run:
            self._record_closed_tabs(reaped)
            self._prune_chrome_tabs(reaped)
        return {"reapedTabs": reaped, **_skip_summary(list((res or {}).get("skipped") or []))}

    def reap_ledger_orphans(
        self,
        *,
        live_tabs: list[dict[str, Any]] | None = None,
        policy: dict[str, Any] | None = None,
        now: float | None = None,
        keep_chrome_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        """Dead-owner, closed-Orca-card, and ended-session reaper: ledger rows past grace, respecting keeps and human touches.

        Unexpired keeps remain protected even after owner death or card closure.
        """
        pol = policy or get_tab_cleanup_policy()
        if pol.get("mode") != "safe-reap":
            return {"reapedTabs": [], "skipped": []}
        rows = TabLedger().classify(
            now,
            idle_sec=float(pol["reapIdleSec"]),
            orphan_grace_sec=float(pol["orphanGraceSec"]),
            session_end_grace_sec=float(pol["sessionEndGraceSec"]),
            card_close_grace_sec=float(pol.get("orcaCardCloseGraceSec", 15)),
        )
        live = {tab_key(t.get("profileId") or "", t["tabId"]): t for t in live_tabs or [] if t.get("opened")}
        _SOFT_PAGE_GUARDS = frozenset(("auth-or-payment-url", "auth-or-payment-title", "stateful-workspace"))
        due, card_due, skipped = [], [], []
        for row in rows:
            if not row["orphan_due"]:
                continue
            tab = live.get(tab_key(row["profile_id"], row["tab_id"]))
            if live_tabs is not None and not tab:
                continue
            # A failed probe in this sweep is final. Never give the orphan
            # pass another chance to discard the same page this cycle.
            reason = tab["reason"] if tab and tab.get("bucket") == "C" else ""
            if reason.startswith("keep") and not row["keep_effective"]:
                reason = ""
            if reason == "user-touched" and row["release_touch"]:
                reason = ""
            is_card_closed = row["status"] == "orphan-orca-card-closed"
            if is_card_closed and reason in _SOFT_PAGE_GUARDS:
                reason = ""
            if row["keep_effective"] or (keep_chrome_ids and row["tab_id"] in keep_chrome_ids):
                reason = reason or "keep"
            if row.get("user_touched") and not row["release_touch"]:
                reason = reason or "user-touched"
            if reason:
                skipped.append({"profileId": row["profile_id"], "tabId": row["tab_id"], "reason": reason})
            elif is_card_closed:
                card_due.append(row)
            else:
                due.append(row)
        res_owner = self.reap_agent_tabs(due, reason="orphan-owner")
        res_card = self.reap_agent_tabs(card_due, reason="orca-card-closed", allow_protected_pages=True)
        reaped = list(res_owner["reapedTabs"]) + list(res_card["reapedTabs"])
        return {"reapedTabs": reaped, **_skip_summary(skipped + res_owner["skipped"] + res_card["skipped"])}

    def agent_tabs_report(
        self,
        *,
        cleanup: bool = False,
        close: bool = False,
        dry_run: bool = False,
        idle_minutes: float | None = None,
        orphans_only: bool = False,
        item: int | None = None,
        session: str | None = None,
        stale: bool = False,
        force: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        """`fmu tabs status|cleanup|close`: classify live tabs and act only on FMU-opened, ledger-tracked ones."""
        from fmu.orca_context import default_orca_data_dir, resolve_item_match_keys

        pol = get_tab_cleanup_policy()
        idle_sec = float(idle_minutes) * 60.0 if idle_minutes is not None else float(pol["reapIdleSec"])
        cur = time.time() if now is None else float(now)
        acting = bool(cleanup or close)
        live: list[dict[str, Any]] = []
        self.sweep_tabs(dry_run=True, now_ms=int(cur * 1000), live_tabs=live)
        ledger = TabLedger()
        rows = {
            tab_key(r["profile_id"], r["tab_id"]): r
            for r in ledger.classify(
                cur,
                idle_sec=idle_sec,
                orphan_grace_sec=float(pol["orphanGraceSec"]),
                session_end_grace_sec=float(pol["sessionEndGraceSec"]),
                card_close_grace_sec=float(pol.get("orcaCardCloseGraceSec", 15)),
                manual=acting,
            )
        }
        item_num = int(item) if item is not None and int(item) > 0 else None
        session_filter = str(session or "").strip() or None
        has_selector = item_num is not None or session_filter is not None
        item_dispatches: set[str] = set()
        item_chats: set[str] = set()
        if item_num is not None:
            dirs = [default_orca_data_dir()] + [
                Path(str(r["orca_data_dir"])) for r in rows.values() if r.get("orca_data_dir")
            ]
            item_dispatches, item_chats = resolve_item_match_keys(item_num, data_dirs=dirs)

        def _matches_selector(row: dict[str, Any]) -> bool:
            if item_num is not None:
                item_hit = (
                    int(row.get("orca_item") or 0) == item_num
                    or (bool(row.get("orca_dispatch_id")) and row["orca_dispatch_id"] in item_dispatches)
                    or (bool(row.get("orca_session_id")) and row["orca_session_id"] in item_chats)
                )
                if not item_hit:
                    return False
            if session_filter is not None:
                candidates = {
                    str(row.get(k) or "").strip()
                    for k in ("orca_session_id", "session_id", "orca_dispatch_id", "orca_terminal_handle", "owner")
                }
                if session_filter not in candidates:
                    return False
            return True

        _SOFT_PAGE_GUARDS = frozenset(("auth-or-payment-url", "auth-or-payment-title", "stateful-workspace"))
        tabs_out: list[dict[str, Any]] = []
        counts = {"total": len(live), "human": 0, "agent": 0, "active": 0, "idle": 0, "orphaned": 0, "keep": 0, "reapable": 0}
        windows: set[Any] = set()
        groups: set[Any] = set()
        plan: list[dict[str, Any]] = []
        matched_rows: list[dict[str, Any]] = []
        for t in live:
            profile = t.get("profileId") or ""
            windows.add((profile, t.get("windowId")))
            if int(t.get("groupId") if t.get("groupId") is not None else -1) >= 0:
                groups.add((profile, t.get("groupId")))
            row = rows.get(tab_key(profile, t["tabId"]))
            if not t.get("opened") or row is None:
                counts["human"] += 1
                continue
            counts["agent"] += 1
            status = row["status"]
            if status == "active":
                counts["active"] += 1
            elif status == "idle":
                counts["idle"] += 1
            else:
                counts["orphaned"] += 1
            keep_held = row["keep_effective"]
            if keep_held:
                counts["keep"] += 1
            orphan = status.startswith("orphan")
            keep_bucket = str(t.get("reason") or "").startswith("keep")
            touch_held = row.get("user_touched") and not row["release_touch"]
            t_reason = str(t.get("reason") or "")
            allow_soft = has_selector or status == "orphan-orca-card-closed"
            other_guard = (
                t.get("bucket") == "C"
                and not keep_bucket
                and t_reason != "user-touched"
                and not (allow_soft and t_reason in _SOFT_PAGE_GUARDS)
            )
            protected = False if force else (other_guard or keep_held or touch_held)
            selected = _matches_selector(row) if has_selector else True
            if has_selector:
                eligible = selected and ((orphan or status == "idle") if stale else True)
            elif orphans_only:
                eligible = orphan and row["orphan_due"]
            else:
                eligible = orphan or status == "idle"
            reapable = eligible and not protected
            if eligible:
                matched_rows.append(row)
            if reapable:
                counts["reapable"] += 1
                plan.append(row)
            tab_entry: dict[str, Any] = {
                "profileId": profile,
                "tabId": int(t["tabId"]),
                "windowId": t.get("windowId"),
                "groupId": t.get("groupId"),
                "groupTitle": t.get("groupTitle") or "",
                "url": sanitize_url(t.get("url")),
                "status": status,
                "idleSec": row["idle_sec"],
                "ownerPid": row.get("owner_pid") or 0,
                "ownerAlive": row.get("owner_alive"),
                "session": row.get("session_id") or "",
                "parentTabId": row.get("parent_tab_id") or 0,
                "keep": keep_held,
                "keepState": row["keep_state"],
                "keepExpiresAt": int(float(row.get("keep_expires_at") or 0)),
                "userTouched": bool(row.get("user_touched")),
                "touchKind": row.get("touch_kind") or "",
                "userTouchedAt": row.get("user_touched_at") or 0,
                "protectedReason": (
                    t_reason
                    if t.get("bucket") == "C" and protected
                    else ("user-touched" if touch_held and protected else ("keep" if keep_held and protected else ""))
                ),
                "reapable": reapable,
            }
            if row.get("orca_item"):
                tab_entry["orcaItem"] = int(row["orca_item"])
            if row.get("orca_session_id"):
                tab_entry["orcaSession"] = str(row["orca_session_id"])
            if row.get("orca_dispatch_id"):
                tab_entry["orcaDispatch"] = str(row["orca_dispatch_id"])
            if row.get("orca_card_status"):
                tab_entry["orcaCardStatus"] = str(row["orca_card_status"])
            tabs_out.append(tab_entry)
        stale_count = counts["idle"] + counts["orphaned"]
        out: dict[str, Any] = {
            "counts": {**counts, "windows": len(windows), "groups": len(groups)},
            "idleOrOrphanedPct": round(100.0 * stale_count / counts["agent"], 1) if counts["agent"] else 0.0,
            "idleTtlSec": int(idle_sec),
            "ledgerPath": str(ledger.path),
            "tabs": tabs_out,
        }
        if acting:
            reason = (
                f"orca-item-{item_num}"
                if item_num is not None
                else (f"orca-session-{session_filter}" if session_filter is not None else "manual-cleanup")
            )
            if force and plan:
                if dry_run:
                    live_url = {tab_key(t.get("profileId") or "", t["tabId"]): t.get("url") for t in live}
                    out["dryRun"] = True
                    out["reaped"] = [
                        {
                            "profileId": r.get("profile_id") or "",
                            "tabId": int(r["tab_id"]),
                            "url": sanitize_url(live_url.get(tab_key(r.get("profile_id") or "", r["tab_id"]), r.get("url_origin"))),
                        }
                        for r in plan
                    ]
                    out.update(_skip_summary([]))
                else:
                    live_url = {tab_key(t.get("profileId") or "", t["tabId"]): t.get("url") for t in live}
                    raw_close = json.loads(
                        self.close_agent_tabs(
                            only_chrome_ids={int(r["tab_id"]) for r in plan},
                            force=True,
                            as_json=True,
                        )
                    )
                    skipped_ids = {int(s["tabId"]) for s in raw_close.get("skipped") or [] if s.get("tabId") is not None}
                    out["dryRun"] = False
                    out["reaped"] = [
                        {
                            "profileId": r.get("profile_id") or "",
                            "tabId": int(r["tab_id"]),
                            "url": sanitize_url(live_url.get(tab_key(r.get("profile_id") or "", r["tab_id"]), r.get("url_origin"))),
                        }
                        for r in plan
                        if int(r["tab_id"]) not in skipped_ids
                    ]
                    out.update(_skip_summary(list(raw_close.get("skipped") or [])))
            else:
                if has_selector:
                    res = self.reap_agent_tabs(plan, reason=reason, dry_run=dry_run, allow_protected_pages=True)
                    reaped_tabs = list(res["reapedTabs"])
                    reap_skipped = list(res["skipped"])
                else:
                    card_plan = [r for r in plan if r["status"] == "orphan-orca-card-closed"]
                    other_plan = [r for r in plan if r["status"] != "orphan-orca-card-closed"]
                    reaped_tabs = []
                    reap_skipped = []
                    if other_plan:
                        res_other = self.reap_agent_tabs(other_plan, reason=reason, dry_run=dry_run, allow_protected_pages=False)
                        reaped_tabs.extend(res_other["reapedTabs"])
                        reap_skipped.extend(res_other["skipped"])
                    if card_plan:
                        res_card = self.reap_agent_tabs(card_plan, reason=reason, dry_run=dry_run, allow_protected_pages=True)
                        reaped_tabs.extend(res_card["reapedTabs"])
                        reap_skipped.extend(res_card["skipped"])
                out["dryRun"] = bool(dry_run)
                out["reaped"] = [
                    {"profileId": r.get("profileId") or "", "tabId": r.get("tabId"), "url": sanitize_url(r.get("url"))}
                    for r in reaped_tabs
                ]
                eligible_keys = {tab_key(r["profile_id"], r["tab_id"]) for r in matched_rows}
                skipped = [
                    {"profileId": t["profileId"], "tabId": t["tabId"], "reason": t["protectedReason"]}
                    for t in tabs_out
                    if t["protectedReason"] and (not has_selector or tab_key(t["profileId"], t["tabId"]) in eligible_keys)
                ]
                out.update(_skip_summary(skipped + reap_skipped))
        return out

    def _list_stale_tabs_inner(
        self,
        *,
        query: str = "",
        window: str | None = None,
        window_id: int | None = None,
        session_name: str | None = None,
        include_internal: bool = False,
        mode: str = "chrome",
    ) -> str:
        res = self.sweep_tabs(dry_run=True)
        q_low = str(query or "").strip().lower()
        win_low = str(window or "").strip().lower()
        sn = str(session_name or "").strip()
        chrome_tid_to_sess: dict[int, str] = {}
        with self._state_lock:
            sessions = list(self._tabs.items())
        for tid_k, s_v in sessions:
            if s_v.is_extension and self._is_session_alive(s_v):
                ctid = getattr(s_v._raw_page, "chrome_tab_id", None)
                if ctid is not None:
                    chrome_tid_to_sess[int(ctid)] = tid_k

        lines: list[str] = []
        chrome_data = res.get("chrome") if isinstance(res.get("chrome"), dict) else None
        if mode != "headless" and chrome_data and isinstance(chrome_data.get("tabs"), list):
            for t in chrome_data["tabs"]:
                if not isinstance(t, dict) or t.get("tabId") is None:
                    continue
                u = str(t.get("url") or "")
                if not include_internal and u.startswith(("chrome://", "devtools://", "chrome-extension://")):
                    continue
                if window_id is not None and t.get("windowId") != int(window_id):
                    continue
                g_title = str(t.get("groupTitle") or "")
                if sn and g_title != sn:
                    continue
                t_title = str(t.get("title") or "").replace("\n", " ").strip()
                if q_low and q_low not in u.lower() and q_low not in t_title.lower() and q_low not in g_title.lower():
                    continue
                if win_low and win_low not in u.lower() and win_low not in t_title.lower():
                    continue
                ctid_i = int(t["tabId"])
                parts = [f"@tab id={ctid_i}"]
                if ctid_i in chrome_tid_to_sess:
                    parts.append(f"session={chrome_tid_to_sess[ctid_i]}")
                parts.append(f"bucket={t.get('bucket', 'user')}")
                if t.get("bucket") != "user":
                    parts.append(f"idle={int(t.get('idleSec') or 0)}s")
                    parts.append(f"reason={t.get('reason') or ''}")
                if t.get("action") and t.get("action") != "keep":
                    parts.append(f"[{t['action']}]")
                if t.get("discarded"):
                    parts.append("[discarded]")
                if t.get("active"):
                    parts.append("[active]")
                if g_title:
                    parts.append(f"group={json.dumps(g_title, ensure_ascii=False)}")
                if len(t_title) > 80:
                    t_title = t_title[:77] + "..."
                parts.append(json.dumps(t_title, ensure_ascii=False))
                parts.append(u)
                lines.append(" ".join(parts))

        hl_data = res.get("headless") if isinstance(res.get("headless"), dict) else {}
        for item in list(hl_data.get("keptTabs") or []) + list(hl_data.get("reapedTabs") or []):
            u = str(item.get("url") or "")
            t_title = str(item.get("title") or "")
            tid_k = str(item.get("tabId") or "")
            if q_low and q_low not in u.lower() and q_low not in t_title.lower() and q_low not in tid_k.lower():
                continue
            act_flag = f" [{item['action']}]" if item.get("action") and item.get("action") != "keep" else ""
            lines.append(
                f'@tab session={tid_k} bridge="playwright" bucket={item.get("bucket", "B")} '
                f'idle={int(item.get("idleSec") or 0)}s reason={item.get("reason") or ""}{act_flag} '
                f'{json.dumps(t_title, ensure_ascii=False)} {u}'
            )

        c_counts = (chrome_data or {}).get("counts") or {}
        hl_reap = int(hl_data.get("reapedCount") or 0)
        header = (
            f'# tabs-lifecycle count={len(lines)} mode="{res["mode"]}" '
            f'chrome_park={int(c_counts.get("parked") or 0)} chrome_reap={int(c_counts.get("reaped") or 0)} '
            f'chrome_collapse={int(c_counts.get("collapsed") or 0)} headless_reap={hl_reap}'
        )
        return "\n".join([header] + lines)

    @staticmethod
    def format_sweep_report(res: dict[str, Any]) -> str:
        c_data = res.get("chrome") if isinstance(res.get("chrome"), dict) else {}
        c_counts = c_data.get("counts") if isinstance(c_data.get("counts"), dict) else {}
        hl = res.get("headless") if isinstance(res.get("headless"), dict) else {}
        orphan_tabs = res.get("orphanReap", {}).get("reapedTabs", [])
        verb = "dry-run" if res.get("dryRun") else "done"
        lines = [
            f'# tab-cleanup {verb} mode="{res.get("mode")}" '
            f'chrome_reaped={int(c_counts.get("reaped") or 0) + len(orphan_tabs)} '
            f'chrome_parked={int(c_counts.get("parked") or 0)} '
            f'chrome_collapsed={int(c_counts.get("collapsed") or 0)} '
            f'protected={int(c_counts.get("bucketC") or 0)} '
            f'headless_reaped={int(hl.get("reapedCount") or 0)}'
        ]
        if c_data.get("error"):
            lines.append(f'# chrome cleanup failed {c_data["error"]}')
        if res.get("skippedCounts"):
            lines.append(f'# skipped {json.dumps(res["skippedCounts"])}')
        for rec in list(c_data.get("reapedTabs") or []) + orphan_tabs:
            lines.append(
                f'- chrome id={rec.get("tabId")} bucket={rec.get("bucket")} reason={rec.get("reason")} '
                f'{json.dumps(str(rec.get("title") or ""), ensure_ascii=False)} {rec.get("url") or ""}'
            )
        for rec in list(hl.get("reapedTabs") or []):
            lines.append(
                f'- headless session={rec.get("tabId")} reason={rec.get("reason")} {rec.get("url") or ""}'
            )
        return "\n".join(lines)

    def _eval_step_via_cdp(
        self, sess: BrowserTabSession, raw_code: str, macro_document: str | None = None,
    ) -> tuple[bool, Any]:
        return eval_step_via_cdp(sess, raw_code, macro_document)

    def _handle_eval_escalations(
        self,
        sess: BrowserTabSession,
        res: dict[str, Any],
        *,
        agent_id: str,
        query: str = "",
        full_table: bool = False,
        full_page: bool = False,
        skip_snapshot: bool = False,
    ) -> None:
        if not isinstance(res, dict):
            return
        escs = res.get("escalations")
        if not isinstance(escs, list) or not escs:
            return
        eval_outs = list(res.get("evalOutputs") or [])
        raw_vals = list(res.get("rawEvalValues") or [])
        errs = list(res.get("errors") or [])
        ran_any = False
        for esc in escs:
            if not isinstance(esc, dict) or esc.get("handled"):
                continue
            reason = esc.get("reason")
            if reason == "eval_csp":
                ran_any = True
                esc["handled"] = True
                try:
                    cur_host = (urlparse(_normalize_nav_url(str(res.get("url") or sess.last_url or ""))).hostname or "").lower()
                    if cur_host:
                        self._strict_csp_hosts.add(cur_host)
                except ValueError:
                    pass
                try:
                    has_val, val = self._eval_step_via_cdp(sess, str(esc.get("code") or ""), esc.get("macroDocument"))
                    if has_val:
                        eval_outs.append(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
                    raw_vals.append(val if has_val else None)
                except _RPC_OR_IO_ERRORS as exc:
                    if esc.get("guarded") or esc.get("macroDocument"):
                        raise RuntimeError(f"[WAIT_FAILED] guarded eval interrupted: {exc}") from exc
                    step_no = esc.get("step", 1)
                    errs.append(f"step {step_no} (eval): {exc}")
            elif reason == "wait_eval_csp":
                ran_any = True
                esc["handled"] = True
                try:
                    cur_host = (urlparse(_normalize_nav_url(str(res.get("url") or sess.last_url or ""))).hostname or "").lower()
                    if cur_host:
                        self._strict_csp_hosts.add(cur_host)
                except ValueError:
                    pass
                timeout_s = max(0.0, min(float(esc.get("timeoutMs") or 5000) / 1000.0, 120.0))
                interval_s = max(0.05, min(float(esc.get("intervalMs") or 250) / 1000.0, 5.0))
                is_change = bool(esc.get("change"))
                deadline = time.monotonic() + timeout_s
                base_str: str | None = None
                has_base = False
                matched = False
                matched_val: Any = None
                matched_str = ""
                while True:
                    if is_user_stopped():
                        break
                    try:
                        has_val, val = self._eval_step_via_cdp(sess, str(esc.get("code") or ""))
                        val_str = (val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)) if has_val else ""
                        if is_change:
                            if not has_base:
                                base_str = val_str
                                has_base = True
                            elif val_str != base_str:
                                matched = True
                                matched_val = val
                                matched_str = val_str
                                break
                        elif has_val and bool(val):
                            matched = True
                            matched_val = val
                            matched_str = val_str
                            break
                    except (RuntimeError, OSError, ValueError, _PlaywrightError):
                        pass
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    time.sleep(min(interval_s, rem))
                if matched:
                    if is_change or not isinstance(matched_val, bool):
                        eval_outs.append(matched_str)
                        raw_vals.append(matched_val)
                elif not esc.get("optional"):
                    step_no = esc.get("step", 1)
                    desc = esc.get("desc") or ("js change" if is_change else "js condition")
                    errs.append(f"step {step_no} (waitFor): timed out after {int(round(timeout_s * 1000))}ms waiting for {desc}")
        if not ran_any:
            return
        res["evalOutputs"] = eval_outs
        res["rawEvalValues"] = raw_vals
        res["errors"] = errs
        if not skip_snapshot:
            try:
                refreshed = evaluate_page(
                    sess._raw_page,
                    "opts => window.__fmu.refreshAfterOcr(opts)",
                    {
                        "agent": agent_id,
                        "query": query,
                        "fullTable": full_table,
                        "fullPage": full_page,
                        "useDiff": bool(res.get("useDiff")),
                    },
                )
                if isinstance(refreshed, dict):
                    res["crc"] = refreshed.get("crc", res.get("crc"))
                    res["seq"] = refreshed.get("seq", res.get("seq"))
                    res["count"] = refreshed.get("count", res.get("count"))
                    res["lines"] = refreshed.get("lines", res.get("lines"))
            except _BROWSER_OPS_ERRORS:
                pass

    def _settle_playwright_navigation(self, sess: BrowserTabSession, prev_url: str, tab_id: str) -> None:
        if sess.is_extension:
            return
        deadline = time.monotonic() + 0.16
        while time.monotonic() < deadline:
            try:
                if sess._raw_page.is_closed():
                    return
                if prev_url and sess._raw_page.url != prev_url:
                    break
            except (TypeError, AttributeError, KeyError):
                raise
            except _BROWSER_OPS_ERRORS:
                break
            time.sleep(0.015)
        try:
            sess._raw_page.wait_for_load_state("domcontentloaded", timeout=10000)
        except _BROWSER_OPS_ERRORS:
            pass
        if not sess._raw_page.is_closed():
            if sess._raw_page.url:
                sess.last_url = sess._raw_page.url
                self._tab_last_urls[tab_id] = sess._raw_page.url
            sess._focus_emulated = False
            sess._runtime_ensured = False
            sess._ocr_checked = False
            sess._ocr_populated = False
            sess.enable_background_focus_emulation()
            sess.ensure_runtime()

    def _dispatch_cdp_mouse_click(self, sess: BrowserTabSession, x: float, y: float) -> None:
        if not sess.is_extension and not self._is_cdp_chrome:
            # Playwright sends move, press and release as one trusted mouse action.
            sess._raw_page.mouse.click(x, y)
        else:
            dispatch_cdp_mouse_click(sess, x, y)

    def _dispatch_captcha_click(self, sess: BrowserTabSession, x: float, y: float, *, warmth: bool = True) -> None:
        if sess.is_extension:
            tid = int(getattr(sess._raw_page, "chrome_tab_id", 0) or 0)
            if tid > 0:
                sess._raw_page._rpc("humanizedClick", {"x": x, "y": y, "warmth": warmth}, timeout=15.0)
                return
            dispatch_cdp_humanized_click(sess, x, y)
            return
        if self._is_cdp_chrome or getattr(sess, "_raw_cdp", None) is not None:
            dispatch_cdp_humanized_click(sess, x, y)
        else:
            dispatch_cdp_mouse_click(sess, x, y)

    def _dispatch_cdp_key(self, sess: BrowserTabSession, raw_key: str) -> None:
        dispatch_cdp_key(sess, raw_key)

    def _dispatch_cdp_text_keys(self, sess: BrowserTabSession, text: str) -> None:
        dispatch_cdp_text_keys(sess, text)

    def _prep_cdp_iframe_target(self, sess: BrowserTabSession, spec: dict[str, Any]) -> dict[str, Any]:
        return prep_cdp_iframe_target(sess, spec)

    def _probe_playwright_iframe(
        self,
        sess: BrowserTabSession,
        spec: dict[str, Any],
        action: str,
        value: str = "",
        *,
        target_frame: Any = None,
    ) -> tuple[dict[str, Any], Any]:
        return probe_playwright_iframe(sess, spec, action, value, target_frame=target_frame)

    def _focus_cdp_iframe_field(
        self, sess: BrowserTabSession, spec: dict[str, Any], action: str, target_frame: Any
    ) -> None:
        focus_cdp_iframe_field(sess, spec, action, target_frame)

    def _clear_cdp_focused_input(
        self,
        sess: BrowserTabSession,
        spec: dict[str, Any],
        *,
        target_frame: Any = None,
    ) -> None:
        clear_cdp_focused_input(sess, spec, target_frame=target_frame)

    def _dispatch_cdp_input(self, sess: BrowserTabSession, spec: dict[str, Any]) -> None:
        dispatch_cdp_input(sess, spec)

    def _captcha_solver_available(self, agent_vision: bool = False) -> bool:
        from .captcha_solver import solver_configured
        from .captcha_vision import vision_available

        return bool(agent_vision or solver_configured() or vision_available())

    def _recaptcha_frame(self, sess: BrowserTabSession) -> dict[str, Any]:
        tid = int(getattr(sess._raw_page, "chrome_tab_id", 0) or 0)
        st = self._ext_bridge.call_rpc("recaptchaFrame", {"tabId": tid}, timeout=10.0)
        return st if isinstance(st, dict) else {}

    def _captcha_open_challenge(self, sess: BrowserTabSession, cap: dict[str, Any]) -> str:
        """Ensure the reCAPTCHA image grid is open: 'open', 'cleared' (checkbox passed) or 'none'."""
        if self._recaptcha_frame(sess).get("imageselect"):
            return "open"
        click_t = self._captcha_eval(sess, "cap => window.__fmu.captchaClickTarget(cap)", cap)
        if isinstance(click_t, dict) and click_t.get("x") is not None:
            self._dispatch_captcha_click(sess, float(click_t["x"]), float(click_t["y"]))
        end = time.monotonic() + 5.0
        while time.monotonic() < end:
            if self._recaptcha_frame(sess).get("imageselect"):
                return "open"
            if not self._captcha_blocked(sess)[0]:
                return "cleared"
            time.sleep(0.4)
        return "none"

    def _captcha_vision_solve(self, sess: BrowserTabSession, cap: dict[str, Any], deadline: float) -> dict[str, Any]:
        from .captcha_vision import solve_recaptcha_grid

        state = self._captcha_open_challenge(sess, cap)
        if state == "cleared":
            return {"solved": True, "rounds": [], "detail": "checkbox cleared"}
        return solve_recaptcha_grid(
            lambda: self._recaptcha_frame(sess),
            lambda x, y: self._dispatch_captcha_click(sess, x, y, warmth=False),
            lambda: not self._captcha_blocked(sess)[0],
            deadline,
        )

    def _captcha_agent_vision_handoff(self, sess: BrowserTabSession) -> dict[str, Any] | None:
        """Screenshot the open reCAPTCHA grid so the driving agent can pick tiles."""
        st = self._recaptcha_frame(sess)
        fr = st.get("frameRect") or {}
        if not st.get("imageselect") or st.get("blocked") or not fr.get("w"):
            return None
        shot = sess._raw_cdp.send(
            "Page.captureScreenshot",
            {
                "format": "png",
                # ~400 px wide keeps the grid legible at ~300 image tokens, even on 2x displays.
                "clip": {"x": fr["pageX"], "y": fr["pageY"], "width": fr["w"], "height": fr["h"], "scale": min(1.0, 400.0 / (fr["w"] * float(fr.get("dpr") or 1)))},
            },
        )
        data = shot.get("data") if isinstance(shot, dict) else None
        if not data:
            return None
        out_dir = Path.home() / ".fmu" / "captcha"
        out_dir.mkdir(parents=True, exist_ok=True)
        for old in sorted(out_dir.glob("grid-*.png"))[:-19]:
            old.unlink(missing_ok=True)
        path = out_dir / f"grid-{int(time.time() * 1000)}.png"
        path.write_bytes(base64.b64decode(data))
        title = " ".join(str(st.get("title") or "").split())
        n = len(st.get("tiles") or [])
        return {
            "path": str(path),
            "prompt": title,
            "grid": 4 if n == 16 else 3,
            "tiles": n,
            "dynamic": "none left" in title.lower(),
            "errors": [e.replace("rc-imageselect-", "") for e in st.get("errors") or []],
        }

    def _captcha_agent_vision_line(self, av: dict[str, Any], prefix: str) -> str:
        g, n = av["grid"], av["tiles"]
        dyn = (
            " Clicked tiles get replaced: pass verify:false to see the new tiles, then captchaTiles([]) to verify."
            if av.get("dynamic")
            else ""
        )
        err = f" reCAPTCHA said: {', '.join(av['errors'])}." if av.get("errors") else ""
        return (
            f'{prefix} needs your vision — reCAPTCHA asks "{av["prompt"]}" ({g}x{g} grid, tiles 1-{n} row-major from top-left).'
            f" View {av['path']} and reply tab.captchaTiles([...]) (step {{\"op\":\"captchaTiles\",\"tiles\":[...]}}).{dyn}{err}"
            " Unsure? captchaTiles({reload:true}) for a new grid; last resort tab.waitForCaptchaClear(120000) for the user."
        )

    def _captcha_agent_tiles(self, sess: BrowserTabSession, step: dict[str, Any]) -> tuple[str, bool]:
        """Click agent-chosen tiles, verify, and report solved or the next round. Returns (line, solved)."""
        if not sess.is_extension:
            return "ERROR captchaTiles: needs a visible-Chrome extension tab", False
        st = self._recaptcha_frame(sess)
        if not st.get("imageselect"):
            if not self._captcha_blocked(sess)[0]:
                return "captchaTiles: challenge already cleared", True
            return "ERROR captchaTiles: no reCAPTCHA image grid is open; run solveCaptcha first", False
        tiles = st.get("tiles") or []
        picks = [int(t) for t in step.get("tiles") or []]
        bad = [t for t in picks if not 0 < t <= len(tiles)]
        if bad:
            return f"ERROR captchaTiles: tiles {bad} out of range 1-{len(tiles)}", False
        click = lambda pt: self._dispatch_captcha_click(sess, float(pt["x"]), float(pt["y"]), warmth=False)  # noqa: E731
        before = list(st.get("imgs") or [])
        if step.get("reload") and st.get("reload"):
            click(st["reload"])
        else:
            for t in picks:
                click(tiles[t - 1])
            if step.get("verify", True):
                time.sleep(0.4)
                st = self._recaptcha_frame(sess)
                if st.get("verify"):
                    click(st["verify"])
        end = time.monotonic() + 10.0
        while time.monotonic() < end:
            time.sleep(0.4)
            if not self._captcha_blocked(sess)[0]:
                return "captchaTiles: solved — challenge cleared", True
            if not step.get("verify", True) and not step.get("reload"):
                now = self._recaptcha_frame(sess).get("imgs") or []
                if all(t - 1 < len(now) and t - 1 < len(before) and now[t - 1] != before[t - 1] for t in picks):
                    time.sleep(2.5)  # replacement tiles fade in slowly on risky sessions
                    break
            elif time.monotonic() > end - 7.0 and self._recaptcha_frame(sess).get("imageselect"):
                time.sleep(0.6)
                break
        av = self._captcha_agent_vision_handoff(sess)
        if av is None:
            if not self._captcha_blocked(sess)[0]:
                return "captchaTiles: solved — challenge cleared", True
            return "ERROR captchaTiles: grid closed but CAPTCHA still unsolved; run solveCaptcha again", False
        verb = "reloaded" if step.get("reload") else f"clicked {len(picks)} tile(s)" + ("" if step.get("verify", True) else " (no verify)")
        return self._captcha_agent_vision_line(av, f"captchaTiles: {verb};"), False

    def _captcha_eval(self, sess: BrowserTabSession, script: str, arg: Any = None) -> Any:
        try:
            if arg is None:
                return evaluate_page(sess._raw_page, script)
            return evaluate_page(sess._raw_page, script, arg)
        except _BROWSER_OPS_ERRORS:
            return None

    def _captcha_blocked(self, sess: BrowserTabSession) -> tuple[bool, dict[str, Any]]:
        cap = self._captcha_eval(sess, "() => window.__fmu && window.__fmu.inspectCaptchaChallenge ? window.__fmu.inspectCaptchaChallenge() : null")
        if isinstance(cap, dict) and cap.get("detected") and cap.get("humanRequired"):
            return True, cap
        return False, cap if isinstance(cap, dict) else {}

    def _captcha_vision_stage(self, sess: BrowserTabSession, cap: dict[str, Any], deadline: float) -> dict[str, Any]:
        try:
            vis = self._captcha_vision_solve(sess, cap, deadline - 5)
        except _RPC_OR_IO_ERRORS as vis_exc:
            return {"solved": False, "method": "local-vision", "detail": f"vision error: {str(vis_exc)[:160]}"}
        return {
            "solved": bool(vis.get("solved")),
            "method": "local-vision",
            "detail": ",".join(vis.get("rounds") or []) if vis.get("solved") else str(vis.get("detail") or "local vision did not clear the challenge"),
        }

    def _captcha_solver_stage(self, sess: BrowserTabSession, cap: dict[str, Any], deadline: float) -> dict[str, Any]:
        from .captcha_solver import CaptchaSolverError, solve_token

        out: dict[str, Any] = {"solved": False, "method": "solver-service", "detail": ""}
        info = self._captcha_eval(sess, "cap => window.__fmu.extractCaptchaSolveInfo(cap)", cap)
        if not isinstance(info, dict) or not str(info.get("sitekey") or ""):
            out["detail"] = "no sitekey extractable for solver service"
            return out
        kind = str(info.get("kind") or cap.get("kind") or "recaptcha")
        try:
            token = solve_token(
                kind,
                str(info["sitekey"]),
                str(info.get("pageurl") or sess.last_url or ""),
                enterprise=bool(info.get("enterprise")),
                timeout_s=min(150.0, max(20.0, deadline - time.monotonic() - 8.0)),
                extra={k: info.get(k) for k in ("dataS", "sa", "action", "cdata")},
            )
        except CaptchaSolverError as exc:
            out["detail"] = str(exc)[:200]
            return out
        inj = self._captcha_eval(sess, "([kind, tok]) => window.__fmu.injectCaptchaToken(kind, tok)", [kind, token])
        fields = int((inj or {}).get("fields") or 0) if isinstance(inj, dict) else 0
        verify_end = time.monotonic() + 6.0
        while time.monotonic() < verify_end:
            time.sleep(0.5)
            if not self._captcha_blocked(sess)[0]:
                return {"solved": True, "method": "solver-service", "detail": f"fields={fields}"}
        out["detail"] = f"token injected (fields={fields}) but challenge still reported unsolved" if fields else "token could not be injected"
        return out

    def _captcha_pipeline(
        self,
        sess: BrowserTabSession,
        spec: dict[str, Any],
        *,
        tab_id: str,
        soft_click: bool = True,
        human_fallback: bool = True,
    ) -> dict[str, Any]:
        """Autonomous in-page CAPTCHA solve pipeline: trusted checkbox click,
        optional third-party solver-service token injection, then same-tab
        human handoff as the final fallback. Returns a structured result."""
        t0 = time.monotonic()
        timeout_ms = float(spec.get("timeoutMs") or 120000)
        deadline = t0 + max(5.0, min(timeout_ms, 180000.0)) / 1000.0
        use_solver = bool(spec.get("useSolver", True))
        out: dict[str, Any] = {"solved": False, "method": "", "ms": 0.0, "detail": ""}

        blocked, cap_now = self._captcha_blocked(sess)
        if not blocked:
            out.update(solved=True, method="already-clear", ms=round((time.monotonic() - t0) * 1000, 1))
            return out

        if soft_click:
            click_t = self._captcha_eval(sess, "cap => window.__fmu.captchaClickTarget(cap)", cap_now)
            if isinstance(click_t, dict) and click_t.get("x") is not None:
                try:
                    self._dispatch_captcha_click(sess, float(click_t["x"]), float(click_t["y"]))
                    grace_end = time.monotonic() + 8.0
                    challenge_open_since = 0.0
                    while time.monotonic() < grace_end:
                        time.sleep(0.25)
                        blocked, cap_now = self._captcha_blocked(sess)
                        if not blocked:
                            out.update(solved=True, method="checkbox-click", ms=round((time.monotonic() - t0) * 1000, 1))
                            return out
                        # Adaptive escalation: if the risk engine rejected the click and
                        # opened the image-challenge frame instead, further checkbox waiting
                        # is pointless — escalate to the solver/handoff layers immediately.
                        if str(cap_now.get("stage") or "") == "challenge":
                            if not challenge_open_since:
                                challenge_open_since = time.monotonic()
                            elif time.monotonic() - challenge_open_since > 1.5:
                                out["detail"] = "image challenge opened after click"
                                break
                        else:
                            challenge_open_since = 0.0
                except _RPC_OR_IO_ERRORS as click_exc:
                    out["detail"] = f"click error: {str(click_exc)[:180]}"


        if blocked and use_solver and time.monotonic() < deadline - 10:
            from .captcha_solver import solver_supports
            from .captcha_vision import vision_available

            kind_now = str(cap_now.get("kind") or "")
            stages = [("solver", self._captcha_solver_stage)] if solver_supports(kind_now) else []
            if sess.is_extension and kind_now == "recaptcha" and vision_available():
                stages.append(("vision", self._captcha_vision_stage))
            for _name, stage in stages:
                if time.monotonic() > deadline - 10:
                    break
                res = stage(sess, cap_now, deadline)
                if res.get("solved"):
                    out.update(solved=True, method=res["method"], ms=round((time.monotonic() - t0) * 1000, 1), detail=str(res.get("detail") or ""))
                    return out
                out["detail"] = str(res.get("detail") or out["detail"])
                blocked, cap_now = self._captcha_blocked(sess)
                if not blocked:
                    out.update(solved=True, method=res["method"], ms=round((time.monotonic() - t0) * 1000, 1))
                    return out
            if not stages and not out["detail"] and kind_now:
                out["detail"] = f"no configured solver supports {kind_now}"

        if blocked and sess.is_extension and spec.get("agentVision", True) and str(cap_now.get("kind") or "") == "recaptcha":
            state = self._captcha_open_challenge(sess, cap_now)
            if state == "cleared":
                out.update(solved=True, method="checkbox-click", ms=round((time.monotonic() - t0) * 1000, 1))
                return out
            av = self._captcha_agent_vision_handoff(sess) if state == "open" else None
            if av:
                out.update(method="agent-vision", agentVision=av, ms=round((time.monotonic() - t0) * 1000, 1))
                return out

        if human_fallback:
            while blocked and time.monotonic() < deadline:
                time.sleep(1.0)
                blocked, cap_now = self._captcha_blocked(sess)
            if not blocked:
                out.update(solved=True, method="human-handoff", ms=round((time.monotonic() - t0) * 1000, 1))
                return out

        out["ms"] = round((time.monotonic() - t0) * 1000, 1)
        if not out["method"]:
            out["method"] = "unsolved"
        return out

    def _captcha_pipeline_eval_line(self, pipe: dict[str, Any]) -> str:
        if pipe.get("agentVision"):
            return self._captcha_agent_vision_line(pipe["agentVision"], "solveCaptcha:")
        if pipe.get("solved"):
            return f"solveCaptcha: solved via {pipe.get('method')} in {pipe.get('ms')}ms"
        detail = str(pipe.get("detail") or "").strip()
        suffix = f" — {detail}" if detail else ""
        return f"solveCaptcha: unsolved after {pipe.get('ms')}ms{suffix}"

    def _captcha_continuation(
        self,
        sess: BrowserTabSession,
        res: dict[str, Any],
        cur_steps: list[dict[str, Any]],
        *,
        tab_id: str,
    ) -> tuple[list[dict[str, Any]], str] | None:
        """Run the solve pipeline for a solver escalation result. Returns
        (remaining_steps, report_line) when the batch should continue."""
        solve_step = res.get("solveCaptchaStep") if isinstance(res.get("solveCaptchaStep"), dict) else None
        needed = res.get("captchaSolverNeeded") if isinstance(res.get("captchaSolverNeeded"), dict) else None
        tiles_step = res.get("captchaTilesStep") if isinstance(res.get("captchaTilesStep"), dict) else None
        if solve_step is None and needed is None and tiles_step is None:
            return None
        nxt = res.get("nextStepIndex")
        if not isinstance(nxt, int) or nxt > len(cur_steps):
            return None
        rem_steps = [dict(st) if isinstance(st, dict) else st for st in cur_steps[nxt:]]
        if tiles_step is not None:
            line, solved = self._captcha_agent_tiles(sess, tiles_step)
            return (rem_steps if solved else []), line
        if solve_step is not None and solve_step.get("preClick"):
            pipe = self._captcha_pipeline(sess, solve_step, tab_id=tab_id, soft_click=True, human_fallback=True)
            line = self._captcha_pipeline_eval_line(pipe)
            if pipe.get("agentVision"):
                return [], f"{line} Then repeat your click."
            if not pipe.get("solved"):
                return [], f"ERROR {line} — did not click Submit past the unsolved CAPTCHA"
            if rem_steps and isinstance(rem_steps[0], dict):
                rem_steps[0] = {**rem_steps[0], "captchaPreSolved": True}
            return rem_steps, line.replace("solveCaptcha:", "solveCaptcha (before submit):", 1)
        if solve_step is not None:
            pipe = self._captcha_pipeline(sess, solve_step, tab_id=tab_id, soft_click=True, human_fallback=True)
        else:
            spec = {"captcha": needed, "timeoutMs": 170000, "useSolver": True}
            pipe = self._captcha_pipeline(sess, spec, tab_id=tab_id, soft_click=False, human_fallback=False)
            if rem_steps and isinstance(rem_steps[0], dict):
                rem_steps[0] = {**rem_steps[0], "captchaSolverDone": True}
        line = self._captcha_pipeline_eval_line(pipe)
        if pipe.get("agentVision"):
            return [], line
        if solve_step is not None and not pipe.get("solved") and not solve_step.get("optional"):
            line = f"ERROR {line}"
        return rem_steps, line

    def _eval_batch_handling_navigation(
        self,
        sess: BrowserTabSession,
        payload: dict[str, Any],
        *,
        tab_id: str,
    ) -> dict[str, Any]:
        form_target = payload.get("formTarget")
        guarded = payload.get("guarded", False) or bool(form_target)
        prev_url = str(getattr(sess._raw_page, "url", "") or sess.last_url or "")
        orig_steps = list(payload.get("steps") or [])
        form_batch = bool(payload.get("formBatchId") or form_target) or has_form_steps(orig_steps)
        can_cdp_click = (not sess.is_extension) and (sess._raw_cdp is not None)
        post_nav_safe_ops = {
            "wait",
            "sleep",
            "delay",
            "settle",
            "waitfor",
            "wait_for",
            "waituntil",
            "text",
            "readtext",
            "readmain",
            "eval",
            "evaluate",
            "snapshot",
            "diff",
        }

        def _sync_out_meta(out: Any) -> dict[str, Any]:
            if not isinstance(out, dict):
                return {}
            u_out = out.get("url")
            if isinstance(u_out, str) and u_out:
                sess.last_url = u_out
                self._tab_last_urls[tab_id] = u_out
                if sess.is_extension:
                    sess._raw_page.url = u_out
            if "title" in out:
                t_out = str(out.get("title") or "")
                sess.last_title = t_out
                self._tab_last_titles[tab_id] = t_out
                if sess.is_extension:
                    sess._raw_page.title = t_out
            return out

        def _invoke(p: dict[str, Any]) -> dict[str, Any]:
            if "defaultCaptchaHandoff" not in p and (sess.is_extension or self._is_cdp_chrome):
                p = {**p, "defaultCaptchaHandoff": True}
            if "captchaSolverAvailable" not in p and p.get("defaultCaptchaHandoff"):
                p = {**p, "captchaSolverAvailable": self._captcha_solver_available(agent_vision=sess.is_extension)}
            if "strictCsp" not in p and self._strict_csp_hosts:
                cur_u = str(getattr(sess._raw_page, "url", "") or sess.last_url or "")
                try:
                    cur_h = (urlparse(_normalize_nav_url(cur_u)).hostname or "").lower()
                except ValueError:
                    cur_h = ""
                if cur_h and cur_h in self._strict_csp_hosts:
                    p = {**p, "strictCsp": True}
            try:
                out = evaluate_page(sess._raw_page, "req => window.__fmu.executeBatch(req)", p)
            except _RPC_OR_IO_ERRORS as inner_exc:
                if form_target:
                    raise RuntimeError(f"Form batch failed: {inner_exc}") from inner_exc
                if guarded:
                    sess._runtime_ensured = False
                    if USER_STOPPED_ERROR in str(inner_exc):
                        raise
                    raise RuntimeError(
                        f"[WAIT_FAILED] guarded batch interrupted, completion uncertain: {inner_exc}"
                    ) from inner_exc
                msg = str(inner_exc)
                if (
                    "window.__fmu" in msg
                    or ("executeBatch" in msg and "undefined" in msg)
                    or "Cannot read properties of undefined" in msg
                ):
                    sess._focus_emulated = False
                    sess.enable_background_focus_emulation()
                    sess.ensure_runtime(force=True)
                    out = evaluate_page(sess._raw_page, "req => window.__fmu.executeBatch(req)", p)
                    return _sync_out_meta(out)
                raise
            if guarded and (not isinstance(out, dict) or out.get("didNavigate") or out.get("navigated")):
                kind = "Form" if form_target else "[WAIT_FAILED] guarded"
                raise RuntimeError(f"{kind} batch interrupted, completion uncertain")
            if form_batch:
                _check_form_result(out)
                # Intermediate chunks omit host file handling except for an
                # explicit upload boundary. Never discard an implicit upload.
                if p.get("skipSnapshot"):
                    for esc in out.get("escalations") or []:
                        if esc.get("reason") != "file_input" or esc.get("handled"):
                            continue
                        index = int(esc["step"]) - 1 - int(p.get("stepOffset") or 0)
                        step = p["steps"][index]
                        if not step.get("files") and (step.get("op") or step.get("action")) != "upload":
                            raise RuntimeError("Use an upload step before dependent actions")
            return _sync_out_meta(out)

        if sess.is_extension:
            cur_payload = payload
            acc: dict[str, Any] | None = None
            step_offset = int(payload.get("stepOffset") or 0)
            for _cont in range(4):
                try:
                    res = _invoke(cur_payload)
                except _RPC_OR_IO_ERRORS as exc:
                    if guarded or _cont > 0 or not _is_navigation_error(exc) or sess._raw_page.is_closed():
                        raise
                    time.sleep(0.08)
                    nav_trigger_idx = next(
                        (
                            idx
                            for idx, stp in enumerate(orig_steps)
                            if str(stp.get("op") or stp.get("action") or "").lower()
                            in ("click", "press", "key", "eval", "evaluate", "webmcp", "calltool")
                        ),
                        -1,
                    )
                    rem_steps = (
                        [
                            stp
                            for stp in orig_steps[nav_trigger_idx + 1 :]
                            if str(stp.get("op") or stp.get("action") or "").lower() in post_nav_safe_ops
                        ]
                        if nav_trigger_idx >= 0
                        else []
                    )
                    follow_payload = dict(cur_payload)
                    follow_payload["steps"] = rem_steps
                    if not follow_payload.get("skipSnapshot"):
                        follow_payload["diff"] = False
                    follow_payload["virtualTools"] = self.get_macros_for_url(sess.last_url)
                    res = _invoke(follow_payload)
                    res["didNavigate"] = True
                if acc is not None:
                    res["errors"] = list(acc.get("errors") or []) + list(res.get("errors") or [])
                    res["evalOutputs"] = list(acc.get("evalOutputs") or []) + list(res.get("evalOutputs") or [])
                    res["rawEvalValues"] = list(acc.get("rawEvalValues") or []) + list(res.get("rawEvalValues") or [])
                    res["escalations"] = list(acc.get("escalations") or []) + list(res.get("escalations") or [])
                    if isinstance(res.get("timings"), dict) and isinstance(acc.get("timings"), dict):
                        res["timings"]["execMs"] = round(
                            float(res["timings"].get("execMs") or 0) + float(acc["timings"].get("execMs") or 0), 2
                        )
                cont = self._captcha_continuation(sess, res, list(cur_payload.get("steps") or []), tab_id=tab_id)
                if cont is None:
                    return res
                rem_steps, report_line = cont
                acc = res
                acc.setdefault("evalOutputs", [])
                acc["evalOutputs"] = list(acc.get("evalOutputs") or []) + [report_line]
                step_offset += int(res.get("nextStepIndex") or 0)
                cur_payload = dict(cur_payload)
                cur_payload["steps"] = rem_steps
                cur_payload["stepOffset"] = step_offset
                cur_payload["hadPreSteps"] = True
            return res

        cur_steps = orig_steps
        step_offset = int(payload.get("stepOffset") or 0)
        had_pre_steps = bool(payload.get("hadPreSteps"))
        cur_diff = payload.get("diff")
        did_navigate = False
        acc_errors: list[Any] = []
        acc_evals: list[Any] = []
        acc_raw_vals: list[Any] = []
        acc_escalations: list[Any] = []
        acc_exec_ms = 0.0
        last_cursor: Any = None
        max_slices = max(8, len(orig_steps) + 6)
        res: dict[str, Any] = {}

        for _ in range(max_slices):
            slice_payload = dict(payload)
            slice_payload["steps"] = cur_steps
            slice_payload["stepOffset"] = step_offset
            slice_payload["hadPreSteps"] = had_pre_steps
            if cur_diff is not None:
                slice_payload["diff"] = cur_diff
            slice_payload["cdpClick"] = can_cdp_click
            slice_payload["virtualTools"] = self.get_macros_for_url(sess.last_url)
            try:
                res = _invoke(slice_payload)
            except _RPC_OR_IO_ERRORS as exc:
                if guarded or not _is_navigation_error(exc) or sess._raw_page.is_closed():
                    raise
                self._settle_playwright_navigation(sess, prev_url, tab_id)
                prev_url = str(getattr(sess._raw_page, "url", "") or sess.last_url or "")
                did_navigate = True
                nav_trigger_idx = next(
                    (
                        idx
                        for idx, stp in enumerate(cur_steps)
                        if str(stp.get("op") or stp.get("action") or "").lower()
                        in ("click", "press", "key", "eval", "evaluate", "webmcp", "calltool")
                    ),
                    -1,
                )
                if nav_trigger_idx >= 0:
                    step_offset += nav_trigger_idx + 1
                    cur_steps = [
                        stp
                        for stp in cur_steps[nav_trigger_idx + 1 :]
                        if str(stp.get("op") or stp.get("action") or "").lower() in post_nav_safe_ops
                    ]
                elif not all(
                    str(stp.get("op") or stp.get("action") or "").lower()
                    in {"waitfor", "wait_for", "waituntil", "text", "readtext", "readmain", "snapshot", "diff"}
                    for stp in cur_steps
                ):
                    step_offset += len(cur_steps)
                    cur_steps = []
                had_pre_steps = True
                if not payload.get("skipSnapshot"):
                    cur_diff = False
                if payload.get("skipSnapshot") and not cur_steps:
                    return {
                        "didNavigate": True,
                        "url": prev_url,
                        "title": sess.last_title,
                        "errors": acc_errors,
                        "evalOutputs": acc_evals,
                        "rawEvalValues": acc_raw_vals,
                        "escalations": acc_escalations,
                        "cursor": last_cursor,
                        "canvases": [],
                        "timings": {"execMs": round(acc_exec_ms, 2)},
                        "lines": [],
                    }
                continue

            acc_errors.extend(res.get("errors") or [])
            acc_evals.extend(res.get("evalOutputs") or [])
            acc_raw_vals.extend(res.get("rawEvalValues") or [])
            acc_escalations.extend(res.get("escalations") or [])
            tm = res.get("timings") if isinstance(res.get("timings"), dict) else {}
            acc_exec_ms += float(tm.get("execMs") or 0.0)
            if res.get("cursor") is not None:
                last_cursor = res.get("cursor")

            cdp_click = res.get("cdpClick") if isinstance(res, dict) else None
            cdp_input = res.get("cdpInput") if isinstance(res, dict) else None
            if (isinstance(cdp_click, dict) or isinstance(cdp_input, dict)) and can_cdp_click:
                next_idx = int(res.get("nextStepIndex") if res.get("nextStepIndex") is not None else len(cur_steps))
                click_url = str(res.get("url") or getattr(sess._raw_page, "url", "") or prev_url)
                step_offset += next_idx
                cur_steps = cur_steps[next_idx:] if next_idx < len(cur_steps) else []
                had_pre_steps = True
                action_label = "click" if isinstance(cdp_click, dict) else str((cdp_input or {}).get("kind") or "input")
                try:
                    if isinstance(cdp_click, dict):
                        if res.get("captchaClick"):
                            self._dispatch_captcha_click(sess, float(cdp_click["x"]), float(cdp_click["y"]))
                        else:
                            self._dispatch_cdp_mouse_click(sess, float(cdp_click["x"]), float(cdp_click["y"]))
                    elif isinstance(cdp_input, dict):
                        self._dispatch_cdp_input(sess, cdp_input)
                except _RPC_OR_IO_ERRORS as click_exc:
                    if form_batch:
                        raise RuntimeError(f"Form step {step_offset} ({action_label}) failed: {click_exc}") from click_exc
                    if guarded or not _is_navigation_error(click_exc):
                        acc_errors.append(f"step {step_offset} ({action_label}): {click_exc}")
                if not sess._raw_page.is_closed():
                    post_click_url = str(getattr(sess._raw_page, "url", "") or "")
                    if click_url and post_click_url and post_click_url != click_url:
                        sess.last_url = post_click_url
                        self._tab_last_urls[tab_id] = post_click_url
                        if not _same_origin_and_path(click_url, post_click_url):
                            self._settle_playwright_navigation(sess, click_url, tab_id)
                            prev_url = str(getattr(sess._raw_page, "url", "") or sess.last_url or "")
                            did_navigate = True
                            if not payload.get("skipSnapshot"):
                                cur_diff = False
                if payload.get("skipSnapshot") and not cur_steps:
                    return {
                        "didNavigate": did_navigate,
                        "url": str(getattr(sess._raw_page, "url", "") or sess.last_url or ""),
                        "title": sess.last_title,
                        "errors": acc_errors,
                        "evalOutputs": acc_evals,
                        "rawEvalValues": acc_raw_vals,
                        "escalations": acc_escalations,
                        "cursor": last_cursor,
                        "canvases": [],
                        "timings": {"execMs": round(acc_exec_ms, 2)},
                        "lines": [],
                    }
                continue

            if isinstance(res, dict) and (isinstance(res.get("solveCaptchaStep"), dict) or isinstance(res.get("captchaSolverNeeded"), dict) or isinstance(res.get("captchaTilesStep"), dict)):
                cont = self._captcha_continuation(sess, res, cur_steps, tab_id=tab_id)
                if cont is not None:
                    next_idx = int(res.get("nextStepIndex") if res.get("nextStepIndex") is not None else len(cur_steps))
                    step_offset += next_idx
                    cur_steps, report_line = cont
                    had_pre_steps = True
                    acc_evals.append(report_line)
                    if payload.get("skipSnapshot") and not cur_steps:
                        return {
                            "didNavigate": did_navigate,
                            "url": str(getattr(sess._raw_page, "url", "") or sess.last_url or ""),
                            "title": sess.last_title,
                            "errors": acc_errors,
                            "evalOutputs": acc_evals,
                            "rawEvalValues": acc_raw_vals,
                            "escalations": acc_escalations,
                            "cursor": last_cursor,
                            "canvases": [],
                            "timings": {"execMs": round(acc_exec_ms, 2)},
                            "lines": [],
                        }
                    continue

            if isinstance(res, dict) and res.get("navigated"):
                next_idx = int(res.get("nextStepIndex") if res.get("nextStepIndex") is not None else len(cur_steps))
                nav_from = str(res.get("url") or prev_url)
                step_offset += next_idx
                cur_steps = cur_steps[next_idx:] if next_idx < len(cur_steps) else []
                had_pre_steps = True
                self._settle_playwright_navigation(sess, nav_from, tab_id)
                prev_url = str(getattr(sess._raw_page, "url", "") or sess.last_url or "")
                did_navigate = True
                if not payload.get("skipSnapshot"):
                    cur_diff = False
                if payload.get("skipSnapshot") and not cur_steps:
                    return {
                        "didNavigate": True,
                        "url": prev_url,
                        "title": sess.last_title,
                        "errors": acc_errors,
                        "evalOutputs": acc_evals,
                        "rawEvalValues": acc_raw_vals,
                        "escalations": acc_escalations,
                        "cursor": last_cursor,
                        "canvases": [],
                        "timings": {"execMs": round(acc_exec_ms, 2)},
                        "lines": [],
                    }
                continue

            break

        if isinstance(res, dict):
            if did_navigate:
                res["didNavigate"] = True
            res["errors"] = acc_errors
            res["evalOutputs"] = acc_evals
            res["rawEvalValues"] = acc_raw_vals
            res["escalations"] = acc_escalations
            if last_cursor is not None and not res.get("cursor"):
                res["cursor"] = last_cursor
            if isinstance(res.get("timings"), dict):
                res["timings"]["execMs"] = round(acc_exec_ms, 2)
        return res

    def evaluate_value(
        self,
        code: str,
        *,
        agent: str = "default",
        session: str | None = None,
        url: str | None = None,
        mode: str = "chrome",
        session_name: str = "Agent",
        window: str | None = None,
        window_id: int | None = None,
        chrome_tab_id: int | None = None,
        profile: str | None = None,
        reuse_existing: bool = False,
        require_extension: bool = False,
        step_override: dict[str, Any] | None = None,
        text_reads: tuple[BrowserTabSession, list[str]] | None = None,
        pre_steps: list[dict[str, Any]] | None = None,
        guarded: bool = False,
        max_chars: int | None = None,
    ) -> Any:
        if is_user_stopped():
            raise RuntimeError(USER_STOPPED_ERROR)

        guarded = guarded or bool(step_override and _required_wait(step_override))

        def _cap_return_val(val: Any) -> tuple[Any, str, bool]:
            if val is None:
                return None, "", False
            raw_str = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
            eff_cap: int
            if max_chars is not None:
                eff_cap = int(max_chars)
            else:
                try:
                    eff_cap = int(os.environ.get("FMU_MAX_EVAL_CHARS", str(DEFAULT_MAX_EVAL_CHARS)))
                except ValueError:
                    eff_cap = DEFAULT_MAX_EVAL_CHARS
            if eff_cap > 0 and len(raw_str) > eff_cap:
                if isinstance(val, str):
                    if max_chars is not None:
                        capped = val[:eff_cap]
                    else:
                        capped = (
                            f"{val[:eff_cap]}... "
                            f"[truncated: showing {eff_cap} of {len(val)} chars; set FMU_MAX_EVAL_CHARS to increase]"
                        )
                    return capped, capped, True
                trunc_msg = (
                    f"{raw_str[:eff_cap]}... "
                    f"[truncated: showing {eff_cap} of {len(raw_str)} chars; set FMU_MAX_EVAL_CHARS to increase]"
                )
                return trunc_msg, trunc_msg, True
            return val, raw_str, False

        def _run_once(force_reattach: bool = False) -> Any:
            t0 = time.perf_counter()
            agent_id = str(agent or "default").strip() or "default"
            default_tab = "t1" if agent_id == "default" else f"{agent_id}:t1"
            tab_id = str(session or default_tab)
            group_color = self._get_agent_color(agent_id)
            restore_url = url if url is not None else (self._tab_last_urls.get(tab_id) or "about:blank")
            req_ext = (
                bool(require_extension)
                or mode == "extension"
                or chrome_tab_id is not None
            )
            needs_ext = req_ext or (
                mode == "chrome"
                and os.environ.get("FMU_USE_EXTENSION", "1") != "0"
                and not self._find_chrome_devtools_ws()
                and (
                    self._is_external_url(restore_url)
                    or window is not None
                    or window_id is not None
                    or reuse_existing
                )
            )
            if (
                tab_id not in self._tabs
                or (text_reads and self._tabs[tab_id] is not text_reads[0])
                or not self._is_session_alive(self._tabs[tab_id])
                or (needs_ext and not self._tabs[tab_id].is_extension)
            ):
                if text_reads:
                    raise ValueError(f"Session {tab_id} no longer matches the original tab")
                sess = self._create_tab_inner(
                    url=restore_url,
                    mode=mode,
                    session_name=session_name,
                    tab_id=tab_id,
                    group_color=group_color,
                    window=window,
                    window_id=window_id,
                    chrome_tab_id=chrome_tab_id,
                    profile=profile,
                    reuse_existing=(reuse_existing or force_reattach),
                    require_extension=req_ext,
                    reattach=(force_reattach or (url is None and tab_id not in self._tab_last_urls)),
                    schedule_preview=False,
                )
            else:
                sess = self._tabs[tab_id]
                self._check_chrome_target(sess, chrome_tab_id, profile, window_id, reuse_url=url if reuse_existing else None)
                if (
                    url
                    and url != "about:blank"
                    and url != sess._raw_page.url
                    and not (reuse_existing and _url_matches_target(sess._raw_page.url, url))
                ):
                    norm_u = _normalize_nav_url(url)
                    if norm_u != sess._raw_page.url:
                        sess._raw_page.goto(norm_u, wait_until="domcontentloaded", timeout=15000)
                        sess.last_url = str(getattr(sess._raw_page, "url", "") or norm_u)
                        self._tab_last_urls[tab_id] = sess.last_url
                        sess._focus_emulated = False
                        sess._runtime_ensured = False
            t_att_ms = (time.perf_counter() - t0) * 1000.0
            with sess._exec_lock:
                sess.enable_background_focus_emulation()
                sess.ensure_runtime()
                norm_pre = [normalize_step_dict(dict(ps)) for ps in (pre_steps or []) if isinstance(ps, dict)]
                step_item = normalize_step_dict(dict(step_override)) if step_override is not None else {"op": "eval", "code": str(code)}
                all_steps = [*norm_pre, step_item]
                if text_reads:
                    all_steps = [{"op": "text", "selector": sel, "maxChars": 4000} for sel in text_reads[1]]
                    step_item = all_steps[-1]
                if guarded:
                    _check_guard_budget(all_steps)
                op_name = str(step_item.get("op") or "eval").lower()
                ops_list = [str(st.get("op") or st.get("action") or "").lower() for st in all_steps if (st.get("op") or st.get("action"))]
                cur_host = ""
                try:
                    cur_host = (urlparse(_normalize_nav_url(sess.last_url)).hostname or "").lower()
                except ValueError:
                    pass
                bridge_kind = "mv3" if sess.is_extension else ("cdp" if self._is_cdp_chrome else "playwright")
                if not guarded and not norm_pre and op_name in ("eval", "evaluate") and cur_host and cur_host in self._strict_csp_hosts:
                    t_esc0 = time.perf_counter()
                    try:
                        has_val, val = self._eval_step_via_cdp(sess, str(step_item.get("code") or code))
                        esc_ms = (time.perf_counter() - t_esc0) * 1000.0
                        out_val, out_str, was_trunc = _cap_return_val(val if has_val else None)
                        ev_rec: dict[str, Any] = {
                            "surface": "web",
                            "bridge": bridge_kind,
                            "agent": agent_id,
                            "session": sess.tab_id,
                            "target": sanitize_url_target(sess.last_url),
                            "ops": [op_name],
                            "step_count": 1,
                            "els": 0,
                            "mode_out": "unchanged",
                            "out_chars": len(out_str),
                            "est_tokens": max(1, (len(out_str) + 3) // 4) if out_str else 1,
                            "escalations": ["eval_csp_cached"],
                            "error_count": 0,
                            "errors": [],
                            "timings_ms": {
                                "total": round((time.perf_counter() - t0) * 1000.0, 2),
                                "tab_attach": round(t_att_ms, 2),
                                "bridge_overhead": 0.0,
                                "in_page_exec": round(esc_ms, 2),
                                "in_page_settle": 0.0,
                                "in_page_snap": 0.0,
                                "escalation": 0.0,
                                "ocr": 0.0,
                            },
                        }
                        if was_trunc:
                            ev_rec["truncated_eval"] = True
                        record_perf_event(ev_rec)
                        return out_val
                    except _RPC_OR_IO_ERRORS as csp_exc:
                        record_perf_event(
                            {
                                "surface": "web",
                                "bridge": bridge_kind,
                                "agent": agent_id,
                                "session": sess.tab_id,
                                "target": sanitize_url_target(sess.last_url),
                                "ops": [op_name],
                                "step_count": 1,
                                "escalations": ["eval_csp_cached"],
                                "error_count": 1,
                                "errors": [sanitize_error(f"step 1 (eval): {csp_exc}")],
                                "timings_ms": {"total": round((time.perf_counter() - t0) * 1000.0, 2)},
                            }
                        )
                        raise RuntimeError(f"step 1 (eval): {csp_exc}") from csp_exc

                t_ip0 = time.perf_counter()
                res = self._eval_batch_handling_navigation(
                    sess,
                    {
                        "agent": agent_id,
                        "steps": all_steps,
                        **({"guarded": True} if guarded else {}),
                        **({"stopOnTextError": True} if text_reads else {}),
                        "settle": bool(norm_pre),
                        "skipSnapshot": True,
                        "returnRawEval": True,
                    },
                    tab_id=tab_id,
                )
                ip_wall_ms = (time.perf_counter() - t_ip0) * 1000.0
                t_esc0 = time.perf_counter()
                self._handle_eval_escalations(
                    sess,
                    res,
                    agent_id=agent_id,
                    skip_snapshot=True,
                )
                esc_ms = (time.perf_counter() - t_esc0) * 1000.0
                errs = res.get("errors") or []
                raw_vals = res.get("rawEvalValues")
                eval_outs = res.get("evalOutputs")
                ret_val: Any = None
                if text_reads:
                    if errs:
                        ops_list = ops_list[:len(raw_vals) + 1]
                    capped = [_cap_return_val(v) for v in raw_vals]
                    ret_val = [v for v, _, _ in capped]
                    out_str = "".join(raw for _, raw, _ in capped)
                    was_trunc = any(truncated for _, _, truncated in capped)
                else:
                    if isinstance(raw_vals, list) and raw_vals:
                        ret_val = raw_vals[-1]
                    elif isinstance(eval_outs, list) and eval_outs:
                        ret_val = eval_outs[-1]
                    ret_val, out_str, was_trunc = _cap_return_val(ret_val)
                tm = res.get("timings") if isinstance(res.get("timings"), dict) else {}
                exec_ms = float(tm.get("execMs") or 0.0)
                tot_js_ms = float(tm.get("totalInPageMs") or 0.0)
                nav_w_ms = float(res.get("navWaitMs") or 0.0)
                escs_logged = [
                    "eval_csp_cached"
                    if e.get("reason") == "eval_csp" and e.get("cached")
                    else str(e["reason"])
                    for e in (res.get("escalations") or [])
                    if isinstance(e, dict) and e.get("reason")
                ]
                ev_rec2: dict[str, Any] = {
                    "surface": "web",
                    "bridge": bridge_kind,
                    "agent": agent_id,
                    "session": sess.tab_id,
                    "target": sanitize_url_target(sess.last_url),
                    "ops": ops_list or [op_name],
                    "step_count": len(ops_list),
                    "els": 0,
                    "mode_out": "unchanged",
                    "out_chars": len(out_str),
                    "est_tokens": max(1, (len(out_str) + 3) // 4) if out_str else 1,
                    "escalations": escs_logged,
                    "error_count": len(errs),
                    "errors": [sanitize_error(e) for e in errs[:3]],
                    "timings_ms": {
                        "total": round((time.perf_counter() - t0) * 1000.0, 2),
                        "tab_attach": round(t_att_ms, 2),
                        "bridge_overhead": round(max(0.0, ip_wall_ms - tot_js_ms - nav_w_ms), 2),
                        "nav_wait": round(nav_w_ms, 2),
                        "in_page_exec": round(exec_ms, 2),
                        "in_page_settle": 0.0,
                        "in_page_snap": 0.0,
                        "escalation": round(esc_ms, 2),
                        "ocr": 0.0,
                    },
                }
                if was_trunc:
                    ev_rec2["truncated_eval"] = True
                record_perf_event(ev_rec2)
                if _required_wait(step_item):
                    if was_trunc:
                        raise RuntimeError("[WAIT_FAILED] value exceeds FMU_MAX_EVAL_CHARS")
                    return _confirmed_wait(sess, res)
                if errs:
                    raise RuntimeError("; ".join(str(e) for e in errs))
                return ret_val

        def _run() -> Any:
            try:
                return _run_once(False)
            except _RPC_OR_IO_ERRORS as exc:
                if guarded or text_reads:
                    raise
                msg = str(exc)
                if any(
                    tok in msg
                    for tok in (
                        "No tab with id",
                        "No tab with given id",
                        "No target with given id",
                        "Tab not found",
                        "Target page, context or browser has been closed",
                        "TargetClosedError",
                        "Session closed",
                    )
                ):
                    agent_id = str(agent or "default").strip() or "default"
                    default_tab = "t1" if agent_id == "default" else f"{agent_id}:t1"
                    tab_id = str(session or default_tab)
                    with self._state_lock:
                        self._tabs.pop(tab_id, None)
                    return _run_once(True)
                raise

        eff_agent = str(agent or "default").strip() or "default"
        eff_tid = str(session or ("t1" if eff_agent == "default" else f"{eff_agent}:t1"))
        if self._can_run_direct_mv3(mode=mode, tab_id=eff_tid):
            return _run()
        return self._run_sync(_run)

    def screenshot_tab(
        self,
        *,
        path: str | None = None,
        full_page: bool = False,
        agent: str = "default",
        session: str | None = None,
        mode: str = "chrome",
        session_name: str = "Agent",
        window: str | None = None,
        window_id: int | None = None,
        chrome_tab_id: int | None = None,
        require_extension: bool = False,
    ) -> str:
        if is_user_stopped():
            raise RuntimeError(USER_STOPPED_ERROR)

        def _capture() -> str:
            t0 = time.perf_counter()
            agent_id = str(agent or "default").strip() or "default"
            default_tab = "t1" if agent_id == "default" else f"{agent_id}:t1"
            tab_id = str(session or default_tab)
            sess = self._tabs.get(tab_id)
            if sess is None or not self._is_session_alive(sess):
                sess = self._create_tab_inner(
                    url=self._tab_last_urls.get(tab_id) or "about:blank",
                    mode=mode,
                    session_name=session_name,
                    tab_id=tab_id,
                    group_color=self._get_agent_color(agent_id),
                    window=window,
                    window_id=window_id,
                    chrome_tab_id=chrome_tab_id,
                    require_extension=require_extension,
                    reattach=tab_id not in self._tab_last_urls,
                    schedule_preview=False,
                )
            with sess._exec_lock:
                saved_path, _, _ = sess.capture_screenshot(path=path, full_page=full_page)
            bridge_kind = "mv3" if sess.is_extension else ("cdp" if self._is_cdp_chrome else "playwright")
            record_perf_event(
                {
                    "surface": "web",
                    "bridge": bridge_kind,
                    "agent": agent_id,
                    "session": sess.tab_id,
                    "target": sanitize_url_target(sess.last_url),
                    "ops": ["screenshot"],
                    "step_count": 1,
                    "els": 0,
                    "mode_out": "unchanged",
                    "out_chars": len(saved_path),
                    "est_tokens": max(1, (len(saved_path) + 3) // 4),
                    "error_count": 0,
                    "errors": [],
                    "timings_ms": {"total": round((time.perf_counter() - t0) * 1000.0, 2)},
                }
            )
            return saved_path

        eff_agent = str(agent or "default").strip() or "default"
        eff_tid = str(session or ("t1" if eff_agent == "default" else f"{eff_agent}:t1"))
        if self._can_run_direct_mv3(mode=mode, tab_id=eff_tid):
            return _capture()
        return self._run_sync(_capture)

    def get_tab_errors(self, tab_id: str, *, clear: bool = False) -> list[dict[str, Any]]:
        sess = self._tabs.get(tab_id)
        if sess is None:
            return []
        return sess.get_diagnostics(clear=clear)

    def clear_tab_errors(self, tab_id: str) -> None:
        sess = self._tabs.get(tab_id)
        if sess is not None:
            sess.clear_diagnostics()

    def bg_fetch(self, url: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Tier 2 zero-tab authenticated fetch inside Chrome's MV3 service worker."""
        bridge = self._ext_bridge
        if not bridge.is_connected():
            bridge.wait_connected_if_cold(fallback_timeout=2.0)
        if not bridge.is_connected():
            return {"ok": False, "status": 0, "url": str(url), "error": "Chrome MV3 extension bridge is not connected"}
        spec = dict(opts or {})
        spec["url"] = str(url)
        timeout_s = max(5.0, min(65.0, float(spec.get("timeoutMs", 15000)) / 1000.0 + 3.0))
        for attempt in range(2):
            try:
                res = bridge.call_rpc("bgFetch", spec, timeout=timeout_s)
                return res if isinstance(res, dict) else {"ok": False, "status": 0, "url": str(url), "error": "invalid bgFetch response"}
            except ConnectionError as exc:
                if attempt == 0 and bridge.wait_connected(timeout=1.8):
                    continue
                return {"ok": False, "status": 0, "url": str(url), "error": f"{type(exc).__name__}: {exc}"}
            except _RPC_OR_IO_ERRORS as exc:
                return {"ok": False, "status": 0, "url": str(url), "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": False, "status": 0, "url": str(url), "error": "Chrome MV3 extension bridge is not connected"}

    def bg_fetch_batch(self, requests: list[dict[str, Any]], concurrency: int = 4) -> dict[str, Any]:
        """[4.5] Single-IPC bounded concurrent batch fetch inside Chrome MV3 service worker."""
        bridge = self._ext_bridge
        if not bridge.is_connected():
            bridge.wait_connected(timeout=2.0)
        if not bridge.is_connected():
            return {"ok": False, "count": 0, "error": "Chrome MV3 extension bridge is not connected", "results": []}
        payload = {"requests": list(requests[:200]), "concurrency": max(1, min(6, int(concurrency)))}
        for attempt in range(2):
            try:
                res = bridge.call_rpc("bgFetchBatch", payload, timeout=60.0)
                return res if isinstance(res, dict) else {"ok": False, "count": 0, "error": "invalid bgFetchBatch response", "results": []}
            except ConnectionError as exc:
                if attempt == 0 and bridge.wait_connected(timeout=1.8):
                    continue
                return {"ok": False, "count": 0, "error": f"{type(exc).__name__}: {exc}", "results": []}
            except _RPC_OR_IO_ERRORS as exc:
                return {"ok": False, "count": 0, "error": f"{type(exc).__name__}: {exc}", "results": []}
        return {"ok": False, "count": 0, "error": "Chrome MV3 extension bridge is not connected", "results": []}

    def match_adapter_for_url(self, url: str) -> dict[str, Any] | None:
        """[3.7] Match a concrete URL against installed Site2CLI adapters without regexes."""
        from fmu.site_url_match import match_url

        hits = match_url(url)
        if not hits:
            return None
        top = hits[0]
        return {"site": top.site, "domain": top.domain, "action": top.action, "args": top.args, "template": top.template}

    def webmcp_op(self, op: str, *, tab_id: str | None = None, url: str = "", name: str = "", args: dict[str, Any] | None = None, invocation_id: str = "") -> dict[str, Any]:
        """[3.2] Standalone WebMCP list/schema/invoke/cancel over a live tab."""
        sess = self._find_session_for_tab_or_domain(tab_id or url) if (tab_id or url) else None
        ephemeral_tid = ""
        if sess is None and url:
            sess = self.create_tab(url, mode="chrome", session_name="Agent", reuse_existing=False)
            ephemeral_tid = sess.tab_id
        if sess is None:
            return {"ok": False, "error": "No live tab available (pass --tab or --url)"}
        try:
            sess.ensure_runtime()
            if op == "list":
                tools = evaluate_page(sess._raw_page, "() => { const t = window.__fmu.listWebMcpTools(); return { tools: Array.from(t), unverified: t.unverifiedTools || [], catalog: window.__fmu.buildWebMcpCatalog(4096, true) }; }")
                return {"ok": True, "url": sess.last_url, **(tools if isinstance(tools, dict) else {"tools": []})}
            if op == "schema":
                tools = evaluate_page(sess._raw_page, "() => Array.from(window.__fmu.listWebMcpTools())")
                found = next((t for t in (tools or []) if isinstance(t, dict) and t.get("name") == name), None)
                if found is None:
                    return {"ok": False, "error": f"WebMCP tool not found: {name}"}
                return {"ok": True, "tool": found}
            if op == "invoke":
                res = evaluate_page(sess._raw_page, "([n, a]) => window.__fmu.invokeWebMcp(n, a)", [name, args or {}])
                return {"ok": True, "tool": name, "result": res}
            if op == "cancel":
                return evaluate_page(sess._raw_page, "id => window.__fmu.cancelWebMcpInvocation(id)", invocation_id)
            return {"ok": False, "error": f"Unknown webmcp op: {op}"}
        finally:
            if ephemeral_tid:
                self.close_tab(ephemeral_tid, force=True)

    def _find_session_for_tab_or_domain(self, tab_or_domain: str) -> BrowserTabSession | None:
        key = str(tab_or_domain or "").strip()
        if not key:
            return None
        direct = self._tabs.get(key)
        if direct is not None and self._is_session_alive(direct):
            return direct
        from fmu.headlessify import normalize_domain

        want_dom = normalize_domain(key)
        if not want_dom:
            return None
        for s in list(self._tabs.values()):
            if self._is_session_alive(s) and normalize_domain(s.last_url) == want_dom:
                return s
        return None

    def tab_fetch(
        self, tab_or_domain: str, url: str, opts: dict[str, Any] | None = None, *, agent: str = "default"
    ) -> dict[str, Any]:
        """Tier 3 in-page authenticated fetch inheriting Origin/Referer/CSRF and cookies without DOM clicks."""
        sess = self._find_session_for_tab_or_domain(tab_or_domain)
        if sess is None:
            return {"ok": False, "status": 0, "url": str(url), "error": f"No live tab attached for '{tab_or_domain}'"}
        spec = dict(opts or {})
        # [3.3] Inject optional per-site `_helper.js` when present before tap/page_fetch
        if spec.get("site"):
            from fmu.site_browser import load_site_helper

            helper_js = load_site_helper(str(spec["site"]))
            if helper_js:
                evaluate_page(sess._raw_page, f"() => {{ {helper_js} }}")
        # [3.3] SPA Store Action Bridge (Pinia/Vuex) when `tap` spec is provided
        if isinstance(spec.get("tap"), dict):
            sess.ensure_runtime()
            res = evaluate_page(sess._raw_page, "tapSpec => window.__fmu.spaTap(tapSpec)", spec["tap"])
            return res if isinstance(res, dict) else {"ok": False, "error": "invalid spaTap response"}
        method = str(spec.get("method") or "GET").upper()
        headers = spec.get("headers") if isinstance(spec.get("headers"), dict) else {}
        body = spec.get("body")
        csrf_bindings = spec.get("csrfBindings") if isinstance(spec.get("csrfBindings"), list) else []
        max_chars = int(spec.get("maxChars") or 524288)
        payload_js = json.dumps(
            {
                "url": str(url),
                "method": method,
                "headers": headers,
                "body": body,
                "csrfBindings": csrf_bindings,
                "maxChars": max_chars,
            },
            ensure_ascii=False,
        )
        expr = (
            f"(async () => {{ const p = {payload_js}; const t0 = performance.now(); "
            "const hdrs = Object.assign({}, p.headers || {}); "
            "if (Array.isArray(p.csrfBindings) && p.csrfBindings.length && typeof document !== 'undefined') { "
            "  const cmap = {}; for (const part of String(document.cookie || '').split(';')) { "
            "    const i = part.indexOf('='); if (i > 0) cmap[part.slice(0, i).trim()] = decodeURIComponent(part.slice(i + 1).trim()); "
            "  } "
            "  for (const b of p.csrfBindings) { if (b && b.cookie && b.header && cmap[b.cookie] && !hdrs[b.header]) hdrs[b.header] = cmap[b.cookie]; } "
            "} "
            "let reqBody = undefined; "
            "if (p.body !== undefined && p.body !== null && p.method !== 'GET' && p.method !== 'HEAD') { "
            "  if (typeof p.body === 'string') { reqBody = p.body; } else { reqBody = JSON.stringify(p.body); "
            "    if (!Object.keys(hdrs).some(k => k.toLowerCase() === 'content-type')) hdrs['Content-Type'] = 'application/json'; } "
            "} "
            "const resp = await fetch(p.url, { method: p.method, headers: hdrs, body: reqBody, credentials: 'include' }); "
            "const ct = resp.headers.get('content-type') || ''; "
            "const raw = await resp.text(); "
            "const truncated = raw.length > p.maxChars; "
            "const body = truncated ? raw.slice(0, p.maxChars) : raw; "
            "let parsed = null; "
            "if (!truncated && (ct.toLowerCase().includes('json') || body.trimStart().startsWith('{') || body.trimStart().startsWith('['))) { "
            "  try { parsed = JSON.parse(body); } catch (_) {} "
            "} "
            "return { ok: resp.ok, status: resp.status, url: resp.url || p.url, contentType: ct, body, json: parsed, truncated, ms: +(performance.now() - t0).toFixed(2) }; "
            "})()"
        )
        try:
            res = self.evaluate_value(
                expr,
                agent=agent,
                session=sess.tab_id,
                mode="chrome" if sess.is_extension else "headless",
                max_chars=0,
            )
            return res if isinstance(res, dict) else {"ok": False, "status": 0, "url": str(url), "error": "non-object tabFetch result"}
        except _RPC_OR_IO_ERRORS as exc:
            return {"ok": False, "status": 0, "url": str(url), "error": f"{type(exc).__name__}: {exc}"}

    def start_network_capture(self, tab_id: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        sess = self._tabs.get(tab_id)
        if sess is None or not self._is_session_alive(sess):
            raise RuntimeError(f"Tab not found: {tab_id}")
        spec = dict(opts or {})
        with sess._net_capture_lock:
            sess._net_capture_active = True
            sess._net_capture_records = []
            sess._net_action_seq = 0
            sess._net_action_log = []
        if sess.is_extension:
            chrome_tid = getattr(sess._raw_page, "chrome_tab_id", None)
            if not chrome_tid:
                raise RuntimeError(f"Tab '{tab_id}' has no Chrome tab ID")
            res = sess._raw_page._rpc(
                "startNetworkCapture",
                {
                    "maxEvents": int(spec.get("maxEvents") or 150),
                    "maxBodyChars": int(spec.get("maxBodyChars") or 524288),
                    "includeBodies": bool(spec.get("includeBodies", True)),
                    "readGuard": bool(spec.get("readGuard", False)),
                },
                timeout=10.0,
            )
            return {**(res if isinstance(res, dict) else {}), "ok": True, "tabId": tab_id, "chromeTabId": int(chrome_tid), "capturing": True}
        return {"ok": True, "tabId": tab_id, "capturing": True, "bridge": "playwright"}

    def stop_network_capture(self, tab_id: str) -> dict[str, Any]:
        sess = self._tabs.get(tab_id)
        if sess is None:
            return {"ok": False, "tabId": tab_id, "records": [], "actions": [], "blockedWrites": []}
        ext_records: list[dict[str, Any]] = []
        ext_blocked_writes: list[dict[str, Any]] = []
        if sess.is_extension:
            chrome_tid = getattr(sess._raw_page, "chrome_tab_id", None)
            if chrome_tid:
                try:
                    res = sess._raw_page._rpc("stopNetworkCapture", {}, timeout=10.0, connected_only=True)
                    if isinstance(res, dict):
                        if isinstance(res.get("records"), list):
                            ext_records = res["records"]
                        if isinstance(res.get("blockedWrites"), list):
                            ext_blocked_writes = res["blockedWrites"]
                except (ConnectionError, TimeoutError, RuntimeError):
                    if sess._raw_page.reuse_error:
                        raise
        with sess._net_capture_lock:
            sess._net_capture_active = False
            local_records = list(sess._net_capture_records)
            actions = list(sess._net_action_log)
            sess._net_capture_records = []
            sess._net_action_log = []
        records = local_records if len(local_records) >= len(ext_records) else ext_records
        return {
            "ok": True,
            "tabId": tab_id,
            "capturing": False,
            "records": records,
            "actions": actions,
            "blockedWrites": ext_blocked_writes,
        }

    def get_captured_network(self, tab_id: str, *, clear: bool = False) -> dict[str, Any]:
        sess = self._tabs.get(tab_id)
        if sess is None:
            return {"ok": False, "tabId": tab_id, "capturing": False, "records": [], "actions": []}
        with sess._net_capture_lock:
            records = list(sess._net_capture_records)
            actions = list(sess._net_action_log)
            active = sess._net_capture_active
            if clear:
                sess._net_capture_records = []
                sess._net_action_log = []
        return {"ok": True, "tabId": tab_id, "capturing": active, "records": records, "actions": actions}

    def audit_tab_layout(
        self,
        tab_id: str,
        *,
        widths: list[int] | None = None,
        height: int = 812,
    ) -> dict[str, Any]:
        target_widths = [max(200, int(w)) for w in (widths or [320, 375, 768, 1024, 1280])]
        h = max(160, int(height))

        def _audit() -> dict[str, Any]:
            sess = self._tabs.get(tab_id)
            if sess is None or not self._is_session_alive(sess):
                raise RuntimeError(f"Tab not found: {tab_id}")
            sess.ensure_runtime(force=sess.is_extension)
            had_custom = sess._custom_viewport
            prev_vw, prev_vh = sess.last_vw, sess.last_vh
            by_width: dict[str, list[str]] = {}
            total = 0
            try:
                for w in target_widths:
                    sess.set_viewport(width=w, height=h, mobile=(w < 768))
                    issues = evaluate_page(
                        sess._raw_page,
                        f"async () => {{ window.__fmuExpectedViewport = {{ width: {w}, height: {h} }}; window.dispatchEvent(new Event('resize')); await new Promise((r) => setTimeout(r, 24)); return window.__fmu ? (window.__fmu.collectSnapshot('', 180, true, false, {w}).layoutIssues || []) : []; }}"
                    )
                    issue_list = [str(x) for x in (issues or [])]
                    by_width[str(w)] = issue_list
                    total += len(issue_list)
            finally:
                if had_custom:
                    sess.set_viewport(width=prev_vw, height=prev_vh, mobile=(prev_vw < 768))
                else:
                    sess.set_viewport(reset=True)
                try:
                    evaluate_page(sess._raw_page, "() => { window.dispatchEvent(new Event('resize')); }")
                except _BROWSER_OPS_ERRORS:
                    pass
            out_audit = {
                "clean": total == 0,
                "issueCount": total,
                "widths": by_width,
            }
            bridge_kind = "mv3" if sess.is_extension else ("cdp" if self._is_cdp_chrome else "playwright")
            out_json = json.dumps(out_audit)
            record_perf_event(
                {
                    "surface": "web",
                    "bridge": bridge_kind,
                    "agent": "default",
                    "session": sess.tab_id,
                    "target": sanitize_url_target(sess.last_url),
                    "ops": ["layoutaudit"],
                    "step_count": len(target_widths),
                    "els": total,
                    "mode_out": "unchanged",
                    "out_chars": len(out_json),
                    "est_tokens": max(1, (len(out_json) + 3) // 4),
                    "error_count": 0,
                    "errors": [],
                    "timings_ms": {"total": round((time.perf_counter() - t_aud0) * 1000.0, 2)},
                }
            )
            return out_audit

        t_aud0 = time.perf_counter()
        if self._can_run_direct_mv3(tab_id=tab_id):
            return _audit()
        return self._run_sync(_audit)

    def autofill(
        self, session: str, tab_id: int, origin: str, token: str, document_id: str,
        targets: list[dict[str, str]], handle: str, *, deferred_fields: list[str] | None = None,
    ) -> str:
        """One attempt on an existing MV3 document, outside batch replay and recording."""
        from fmu.autofill_broker import redeem
        from fmu.autofill_extract import normalize_target_origin

        sess = self._tabs.get(session)
        if not sess or not sess.is_extension or not origin or normalize_target_origin(origin) != origin:
            raise ValueError("Autofill requires a live Chrome tab and exact web origin")
        with sess._exec_lock:
            page = sess._raw_page

            def check_tab() -> None:
                if is_user_stopped():
                    raise RuntimeError(USER_STOPPED_ERROR)
                if (self._tabs.get(session) is not sess or page.is_closed()
                        or page.chrome_tab_id != tab_id or not page.profile_id):
                    raise RuntimeError("Autofill tab closed or replaced")

            check_tab()
            params = dict(tabId=tab_id, origin=origin, token=token, documentId=document_id, targets=targets, profile=page.profile_id)
            try:
                probe = page._rpc("autofill", params)
            except (RuntimeError, OSError):
                probe = None
            if (not probe or probe.get("tabId") != tab_id or probe.get("origin") != origin
                    or probe.get("documentId") != document_id or not probe.get("clientId") or probe.get("filled") is not False):
                raise RuntimeError("Autofill tab, document, origin or fields changed")
            check_tab()
            fields = redeem(handle, origin, probe["origin"])
            check_tab()
            names = [t["field"] for t in targets]
            deferred = [str(f) for f in (deferred_fields or []) if f]
            if deferred:
                if (not set(deferred) <= {"username", "password"}
                        or not set(names).issubset(set(fields))
                        or (set(names) | set(deferred)) != set(fields)
                        or not all(fields[n] for n in names)):
                    raise RuntimeError("Unexpected Agent Autofill fields")
            elif set(fields) != set(names) or not all(fields.values()):
                raise RuntimeError("Unexpected Agent Autofill fields")
            split = names.count("code") > 1
            if split and names.count("code") != len(fields["code"]):
                raise RuntimeError("Verification code does not fit the selected inputs")
            digits = iter(fields.get("code", ""))
            values = [next(digits) if split and name == "code" else fields[name] for name in names]
            try:
                result = self._ext_bridge.call_rpc(
                    "autofill", {**params, "values": values},
                    client_id=probe["clientId"],
                )
            except (RuntimeError, OSError):
                result = None
            if not result or result != {**probe, "filled": True}:
                raise RuntimeError("Autofill not confirmed. Check the form before requesting a new handle.")
            if deferred:
                return f"# autofill filled={len(values)} fields={','.join(names)} deferred={','.join(deferred)} [redacted]"
            return f"# autofill filled={len(values)} [redacted]"

    def _visual_batch(self, req: dict[str, Any]) -> str:
        # Use an existing page. Normal batch setup can navigate, close or recycle a tab,
        # expand a macro, attach files, or dispatch trusted clicks outside the renderer.
        agent, tab_id = _batch_target(req)
        client, _ = self.clients.lookup(agent)
        scope = client.short_id if client else None
        sess = self._tabs.get(tab_id)
        chrome_id = req.get("chromeTabId")
        if chrome_id is not None:
            matches = [s for s in list(self._tabs.values()) if s.is_extension and self.in_scope(s.tab_id, scope)
                       and s._raw_page.chrome_tab_id == int(chrome_id)
                       and (not req.get("profile") or s._raw_page.profile_id == req["profile"])]
            if len(matches) > 1:
                return "Error: ambiguous Chrome tab ID. Specify a profile."
            sess = matches[0] if matches else None
        if sess is None or not self.in_scope(sess.tab_id, scope):
            return "Error: preview needs an open tab. Use cua.getTab or fmu open first."

        def render() -> str:
            with sess._exec_lock:
                if sess.is_extension:
                    # Normal MV3 evaluate starts download interception and may mute
                    # an audible tab. Only evaluate the renderer through the bridge.
                    expression = f"window.__fmu?.visualBatch?.({json.dumps(req)})"
                    for js in (expression, IN_PAGE_RUNTIME_JS + "\n" + expression):
                        reply = sess._raw_cdp.send("Runtime.evaluate", {"expression": js, "returnByValue": True})
                        if "exceptionDetails" in reply:
                            raise RuntimeError(reply["result"].get("description", "Annotation failed"))
                        if "value" in reply["result"]:
                            return reply["result"]["value"]
                    return "Error: annotation runtime unavailable"
                sess.ensure_runtime()
                return evaluate_page(sess._raw_page, "req => window.__fmu.visualBatch(req)", req)

        return render() if sess.is_extension else self._run_sync(render)

    def execute_batch(self, req: dict[str, Any]) -> str:
        visual = visual_request(req)
        if visual:
            return USER_STOPPED_ERROR if is_user_stopped() else self._visual_batch(visual)
        validate_execution(req, native=False)
        if req.get("agent") in self.bounds_agents:
            req = {**req, "bounds": True}
        if req.get("observe") == "diff":
            req = {**req, "diff": True}
        is_list_ext = bool(req.get("listExtensions")) or isinstance(req.get("listExtensions"), dict)
        is_set_ext = bool(req.get("setExtensionEnabled")) or isinstance(req.get("setExtensionEnabled"), dict)
        is_install_ext = bool(req.get("installExtension")) or isinstance(req.get("installExtension"), dict)
        is_trigger_ext = bool(req.get("triggerExtensionAction")) or isinstance(req.get("triggerExtensionAction"), dict)
        raw_reload_ext = req.get("reloadExtension")
        is_self_reload_ext = raw_reload_ext is True
        is_cdp_reload_ext = (isinstance(raw_reload_ext, str) and bool(raw_reload_ext.strip())) or isinstance(raw_reload_ext, dict)
        if not any(
            req.get(k) or isinstance(req.get(k), dict)
            for k in ("reset", "bridgeStatus", "listTabs", "listExtensions")
        ) and not is_self_reload_ext and is_user_stopped():
            return USER_STOPPED_ERROR
        if "_bridgeRpc" in req:
            rpc = req["_bridgeRpc"]
            bridge = self._ext_bridge
            if bridge.port != rpc["port"]:
                raise ConnectionError("FMU runtime no longer owns the requested bridge port")
            return json.dumps(bridge.call_rpc(
                rpc["method"], rpc["params"], timeout=rpc["timeout"], client_id=rpc["client_id"]
            ))
        if is_list_ext or is_set_ext or is_install_ext or is_trigger_ext or is_cdp_reload_ext:
            return self._execute_batch_inner(req)
        if not req.get("reset") and (req.get("bridgeStatus") or req.get("listTabs") not in (None, False)):
            return self._execute_batch_inner(req)
        if is_self_reload_ext:
            return self._execute_batch_with_retry(req)
        if not req.get("reset") and not req.get("listTabs"):
            _, tab_id = _batch_target(req)
            mode = str(req.get("mode") or "chrome")
            if self._can_run_direct_mv3(mode=mode, tab_id=tab_id):
                return self._execute_batch_with_retry(req)
        return self._run_sync(lambda: self._execute_batch_with_retry(req))

    def _tool_guards(self, steps: list[dict[str, Any]]) -> tuple[set[str], bool]:
        # The domain can change while the prefix runs. Identify possible host
        # boundaries by name, but never select a macro body from a cached URL.
        names = {_tool_name(s) for s in steps} - {""}
        if not names:
            return set(), False
        macros = self.list_macros()

        def callers(guarded: set[str]) -> set[str]:
            while guarded:
                parents = {m["name"] for m in macros if any(_tool_name(s) in guarded for s in m.get("steps", []))}
                if parents <= guarded:
                    break
                guarded.update(parents)
            return names & guarded

        waits = callers({m["name"] for m in macros if _guarded_macro_steps(m)})
        forms = callers({m["name"] for m in macros if has_form_steps(
            [normalize_step_dict(s) for s in m.get("guardedSteps") or m.get("steps") or []]
        )})
        return waits, bool(forms or names.difference(m["name"] for m in macros))

    def _execute_batch_with_retry(self, req: dict[str, Any]) -> str:
        t0 = time.perf_counter()
        # A prepared autofill plan can be run directly as a list of steps.
        raw_req_steps = req.get("steps")
        for step in raw_req_steps if isinstance(raw_req_steps, list) else []:
            if not isinstance(step, dict):
                continue
            step = normalize_step_dict(step)
            for key in ("chromeTabId", "profile", "windowId"):
                if key in step:
                    if key in req and req[key] != step[key]:
                        raise ValueError(f"Conflicting {key} in steps")
                    if key not in req:
                        req = {**req, key: step[key]}
        guarded_tools, form_tool = self._tool_guards(req.get("steps") or [])
        if form_tool:
            req = {**req, "_form_tool": True}
        if guarded_tools:
            req = {**req, "_guarded": True, "_guarded_tools": guarded_tools}
        try:
            with _tab_request(self) as recycled:
                return self._execute_batch_inner(req)
        except _RPC_OR_IO_ERRORS as exc:
            msg = str(exc)
            if USER_STOPPED_ERROR in msg or is_user_stopped():
                return USER_STOPPED_ERROR
            # A recycled navigation or a prefix before a required wait may already have run.
            if msg.startswith(("Tab reuse interrupted", CREATE_OUTCOME_UNKNOWN)) or req.get("_guarded") or req.get("expect") or any(
                s.get("expect") or _required_wait(normalize_step_dict(s)) for s in req.get("steps") or [] if isinstance(s, dict)
            ):
                raise
            if "MV3 extension not connected on ws://" in msg:
                recent_conn = (
                    hasattr(self._ext_bridge, "had_recent_connection")
                    and self._ext_bridge.had_recent_connection(30.0)
                )
                if recent_conn and self._ext_bridge.wait_connected(timeout=2.0):
                    with _tab_request(self):
                        return self._execute_batch_inner(req)
                raw_steps = req.get("steps")
                record_perf_event(
                    {
                        "surface": "web",
                        "bridge": "mv3",
                        "agent": str(req.get("agent") or "default"),
                        "target": sanitize_url_target(req.get("url")),
                        "step_count": len(raw_steps) if isinstance(raw_steps, list) else 0,
                        "error_count": 1,
                        "errors": [sanitize_error(msg)],
                        "timings_ms": {"total": round((time.perf_counter() - t0) * 1000.0, 2)},
                    }
                )
                raise
            pw_dead = self._raw_browser is not None and not self._is_browser_alive()
            if any(
                tok in msg
                for tok in (
                    "No tab with id",
                    "No tab with given id",
                    "No target with given id",
                    "Tab not found",
                    "Target page, context or browser has been closed",
                    "TargetClosedError",
                    "Connection closed",
                    "Session closed",
                    "Browser has been closed",
                    "Extension WebSocket disconnected",
                    "No MV3 extension connected",
                )
            ) or pw_dead:
                if req.get("chromeTabId") is not None or requires_form_target(req):
                    raise
                if recycled:
                    raise RuntimeError(f"Tab reuse interrupted: {msg}") from exc
                _, tab_id = _batch_target(req)
                with self._state_lock:
                    self._tabs.pop(tab_id, None)
                if pw_dead:
                    self._evict_dead_browser()
                with _tab_request(self):
                    return self._execute_batch_inner(req)
            raw_steps = req.get("steps")
            record_perf_event(
                {
                    "surface": "web",
                    "bridge": str(req.get("mode") or "chrome"),
                    "agent": str(req.get("agent") or "default"),
                    "target": sanitize_url_target(req.get("url")),
                    "step_count": len(raw_steps) if isinstance(raw_steps, list) else 0,
                    "error_count": 1,
                    "errors": [sanitize_error(msg)],
                    "timings_ms": {"total": round((time.perf_counter() - t0) * 1000.0, 2)},
                }
            )
            raise

    def _execute_batch_inner(self, req: dict[str, Any]) -> str:
        t0 = time.perf_counter()
        if req.get("reset"):
            self._reset_inner(agent=req.get("agent") or req.get("cursor"))
            return "# fmu-web state reset"

        if req.get("bridgeStatus"):
            if hasattr(self._ext_bridge, "wait_connected_if_cold"):
                self._ext_bridge.wait_connected_if_cold(fallback_timeout=0.0)
            st = self._ext_bridge.get_status()
            agent_tabs = TabLedger().summary()
            if req.get("format") == "json":
                from fmu import __version__

                return json.dumps({"runtimeVersion": __version__, "formTargets": True, **st, "agentTabs": agent_tabs})
            fb = f' fallbackReason="{st["portFallbackReason"]}"' if st.get("portFallbackReason") else ""
            cw = f' coldWaited={float(st["coldWaitedS"]):.1f}s' if st.get("coldWaitedS") else ""
            cli_info = st.get("client") if isinstance(st.get("client"), dict) else {}
            ver = f' version="{cli_info.get("version")}"' if cli_info.get("version") else ""
            if st.get("extensionBuild"):
                ver += f' extensionBuild={st["extensionBuild"]}'
            fa = (
                f' fileAccess={str(bool(cli_info.get("allowFileSchemeAccess"))).lower()}'
                if cli_info.get("allowFileSchemeAccess") is not None
                else ""
            )
            cc = int(st.get("clientCount") or 0)
            clients_str = f" clients={cc}" if cc > 1 else ""
            lines = [
                f'# fmu-web bridge connected={str(st["connected"]).lower()} '
                f'port={st["port"]} preferredPort={st["preferredPort"]} '
                f'ws="{st["wsUrl"]}"{clients_str}{ver}{fa}{fb}{cw}'
            ]
            if cc > 1:
                for c_info in st.get("clients") or []:
                    if not isinstance(c_info, dict):
                        continue
                    pid_short = str(c_info.get("profileId") or c_info.get("clientId") or "")[:8]
                    lbl = str(c_info.get("profileLabel") or "")
                    lbl_s = f' label="{lbl}"' if lbl else ""
                    def_s = " default=true" if c_info.get("isDefault") else ""
                    wids = c_info.get("windowIds") or []
                    lines.append(f"# profile id={pid_short}{lbl_s}{def_s} windows={wids}")
            if agent_tabs["tracked"]:
                lines.append(
                    f"# agent-tabs tracked={agent_tabs['tracked']} keep={agent_tabs['keep']} deadOwner={agent_tabs['deadOwner']}"
                )
            return "\n".join(lines)

        if req.get("reloadExtension"):
            rel_spec = req["reloadExtension"]
            if rel_spec is True:
                self._ext_bridge.call_rpc("reloadExtension", {}, timeout=3.0, check_stopped=False)
                return "# fmu-web extension reloading"
            from fmu.extension_dev import reload_unpacked_extension

            spec = rel_spec if isinstance(rel_spec, dict) else {"id": str(rel_spec)}
            target_key = str(
                spec.get("id")
                or spec.get("extensionId")
                or spec.get("idOrName")
                or spec.get("id_or_name")
                or spec.get("name")
                or spec.get("extension")
                or ""
            ).strip()
            ext_path = str(spec.get("path") or "").strip() or None
            self_id = str(getattr(self, "_ext_self_id", "") or "")
            if not ext_path and target_key and self_id and target_key == self_id:
                self._ext_bridge.call_rpc("reloadExtension", {}, timeout=3.0, check_stopped=False)
                return "# fmu-web extension reloading"
            reloaded = reload_unpacked_extension(
                target_key,
                path=ext_path,
                enable_in_incognito=bool(spec.get("enableInIncognito") or spec.get("enable_in_incognito")),
                ws_endpoint=spec.get("wsEndpoint") or spec.get("ws_endpoint"),
                browser_url=spec.get("browserUrl") or spec.get("browser_url"),
                user_data_dir=spec.get("userDataDir") or spec.get("user_data_dir"),
                channel=str(spec.get("channel") or "stable"),
                timeout=float(spec.get("timeout") or 15.0),
            )
            if str(spec.get("format") or req.get("format") or "text").lower() == "json":
                return json.dumps(reloaded, ensure_ascii=False)
            name_part = f' name={json.dumps(reloaded["name"], ensure_ascii=False)}' if reloaded.get("name") else ""
            return f'# extension reloaded id={reloaded["id"]}{name_part} path={json.dumps(reloaded["path"], ensure_ascii=False)}'

        if req.get("installExtension") or isinstance(req.get("installExtension"), dict):
            from fmu.extension_dev import install_unpacked_extension

            raw_inst = req["installExtension"]
            spec = raw_inst if isinstance(raw_inst, dict) else {"path": str(raw_inst)}
            installed = install_unpacked_extension(
                str(spec.get("path") or ""),
                enable_in_incognito=bool(spec.get("enableInIncognito") or spec.get("enable_in_incognito")),
                ws_endpoint=spec.get("wsEndpoint") or spec.get("ws_endpoint"),
                browser_url=spec.get("browserUrl") or spec.get("browser_url"),
                user_data_dir=spec.get("userDataDir") or spec.get("user_data_dir"),
                channel=str(spec.get("channel") or "stable"),
                timeout=float(spec.get("timeout") or 15.0),
            )
            if str(spec.get("format") or req.get("format") or "text").lower() == "json":
                return json.dumps(installed, ensure_ascii=False)
            name_part = f' name={json.dumps(installed["name"], ensure_ascii=False)}' if installed.get("name") else ""
            return f'# extension installed id={installed["id"]}{name_part} path={json.dumps(installed["path"], ensure_ascii=False)}'

        if req.get("triggerExtensionAction") or isinstance(req.get("triggerExtensionAction"), dict):
            from fmu.extension_dev import trigger_extension_action

            raw_trig = req["triggerExtensionAction"]
            spec = raw_trig if isinstance(raw_trig, dict) else {"id": str(raw_trig)}
            target_key = str(
                spec.get("id")
                or spec.get("extensionId")
                or spec.get("idOrName")
                or spec.get("id_or_name")
                or spec.get("name")
                or spec.get("extension")
                or ""
            ).strip()
            resolved_url = str(spec.get("url") or "").strip() or None
            resolved_tid = str(spec.get("targetId") or spec.get("target_id") or "").strip() or None
            chrome_tid = spec.get("chromeTabId") if spec.get("chromeTabId") is not None else spec.get("chrome_tab_id")
            if chrome_tid is not None and not resolved_url and not resolved_tid and getattr(self, "_ext_bridge", None) is not None:
                try:
                    tabs_res = self._ext_bridge.call_rpc("listTabs", {"includeInternal": True}, timeout=3.0, check_stopped=False)
                    tab_list = tabs_res.get("tabs") if isinstance(tabs_res, dict) else (tabs_res if isinstance(tabs_res, list) else [])
                    for t in tab_list or []:
                        if isinstance(t, dict) and int(t.get("id", -1)) == int(chrome_tid):
                            resolved_url = str(t.get("url") or "").strip() or None
                            break
                except (OSError, RuntimeError, TimeoutError, ValueError):
                    resolved_url = None
            triggered = trigger_extension_action(
                target_key,
                target_id=resolved_tid,
                url=resolved_url,
                ws_endpoint=spec.get("wsEndpoint") or spec.get("ws_endpoint"),
                browser_url=spec.get("browserUrl") or spec.get("browser_url"),
                user_data_dir=spec.get("userDataDir") or spec.get("user_data_dir"),
                channel=str(spec.get("channel") or "stable"),
                timeout=float(spec.get("timeout") or 15.0),
            )
            if str(spec.get("format") or req.get("format") or "text").lower() == "json":
                return json.dumps(triggered, ensure_ascii=False)
            name_part = f' name={json.dumps(triggered["name"], ensure_ascii=False)}' if triggered.get("name") else ""
            url_part = f' url={json.dumps(triggered["url"], ensure_ascii=False)}' if triggered.get("url") else ""
            return f'# extension action triggered id={triggered["id"]}{name_part} targetId={triggered["targetId"]}{url_part}'

        if req.get("listExtensions") not in (None, False):
            le_spec = req["listExtensions"]
            if isinstance(le_spec, dict):
                q_val = str(le_spec.get("query") or req.get("query") or "")
                en_raw = le_spec.get("enabled")
                en_filter = bool(en_raw) if isinstance(en_raw, bool) else None
                t_raw = le_spec.get("type") or le_spec.get("extType")
                fmt = str(le_spec.get("format") or req.get("format") or "text").lower()
                raw_wid = (
                    le_spec.get("windowId")
                    if le_spec.get("windowId") is not None
                    else (le_spec.get("window_id") if le_spec.get("window_id") is not None else req.get("windowId"))
                )
            else:
                q_val = le_spec if isinstance(le_spec, str) else str(req.get("query") or "")
                en_filter = None
                t_raw = None
                fmt = str(req.get("format") or "text").lower()
                raw_wid = req.get("windowId") if req.get("windowId") is not None else req.get("window_id")
            wid_filter = int(raw_wid) if raw_wid is not None else None
            items, self_id = self._list_extensions_raw(
                query=q_val,
                enabled=en_filter,
                ext_type=str(t_raw) if t_raw else None,
                window_id=wid_filter,
            )
            public_items = [{k: v for k, v in item.items() if k != "_clientId"} for item in items]
            if fmt == "json":
                return json.dumps(public_items, ensure_ascii=False)
            return self._format_extensions_text(public_items, self_id=self_id)

        if req.get("setExtensionEnabled") or isinstance(req.get("setExtensionEnabled"), dict):
            se_spec = req["setExtensionEnabled"]
            if not isinstance(se_spec, dict):
                raise ValueError("setExtensionEnabled payload must be an object with 'id'/'name' and boolean 'enabled'")
            target_key = (
                se_spec.get("id")
                or se_spec.get("extensionId")
                or se_spec.get("idOrName")
                or se_spec.get("id_or_name")
                or se_spec.get("name")
                or se_spec.get("extension")
                or ""
            )
            raw_wid = (
                se_spec.get("windowId")
                if se_spec.get("windowId") is not None
                else (se_spec.get("window_id") if se_spec.get("window_id") is not None else req.get("windowId"))
            )
            wid_filter = int(raw_wid) if raw_wid is not None else None
            updated = self.set_extension_enabled(
                str(target_key), se_spec.get("enabled"), window_id=wid_filter  # type: ignore[arg-type]
            )
            if str(se_spec.get("format") or req.get("format") or "text").lower() == "json":
                return json.dumps(updated, ensure_ascii=False)
            return self._format_extension_state_text(updated, self_id=getattr(self, "_ext_self_id", ""))

        if req.get("listTabs") not in (None, False):
            lt_spec = req["listTabs"]
            if isinstance(lt_spec, dict):
                return self.list_tabs(
                    query=str(lt_spec.get("query") or req.get("query") or ""),
                    window=str(lt_spec["window"]) if lt_spec.get("window") else (str(req["window"]) if req.get("window") else None),
                    window_id=int(lt_spec["windowId"]) if lt_spec.get("windowId") is not None else (int(req["windowId"]) if req.get("windowId") is not None else None),
                    session_name=str(lt_spec["sessionLabel"]) if lt_spec.get("sessionLabel") else (str(req["sessionLabel"]) if req.get("sessionLabel") else None),
                    profile=str(lt_spec["profile"]) if lt_spec.get("profile") else (str(req["profile"]) if req.get("profile") else None),
                    include_internal=bool(lt_spec.get("includeInternal", False)),
                    mode=str(lt_spec.get("mode") or req.get("mode") or "chrome"),
                    stale=bool(lt_spec.get("stale") or lt_spec.get("lifecycle") or req.get("stale")),
                )
            q_val = lt_spec if isinstance(lt_spec, str) else str(req.get("query") or "")
            return self.list_tabs(
                query=q_val,
                window=str(req["window"]) if req.get("window") else None,
                window_id=int(req["windowId"]) if req.get("windowId") is not None else None,
                session_name=str(req["sessionLabel"]) if req.get("sessionLabel") else None,
                profile=str(req["profile"]) if req.get("profile") else None,
                include_internal=bool(req.get("includeInternal", False)),
                mode=str(req.get("mode") or "chrome"),
                stale=bool(req.get("stale") or req.get("lifecycle")),
            )

        if req.get("saveMacro"):
            m_spec = req["saveMacro"]
            if isinstance(m_spec, str):
                entry = self._save_macro_inner(m_spec)
            elif isinstance(m_spec, dict):
                entry = self._save_macro_inner(
                    name=m_spec.get("name", ""),
                    steps=m_spec.get("steps"),
                    domain=m_spec.get("domain"),
                    description=m_spec.get("description", ""),
                    tab_id=req.get("session"),
                )
            else:
                raise ValueError("Invalid saveMacro specification")
            return f'# fmu-web macro saved name="{entry["name"]}" domain="{entry["domain"]}" steps={len(entry["steps"])}'

        agent_id, tab_id = _batch_target(req)
        default_group = self.group_title(agent_id)
        group_name = str(req.get("sessionLabel") or default_group)
        group_color = self._get_agent_color(agent_id)
        mode = str(req.get("mode") or "chrome")
        require_ext = bool(req.get("requireExtension")) or mode == "extension"
        window_filter = str(req["window"]) if req.get("window") else None
        window_id = int(req["windowId"]) if req.get("windowId") is not None else None
        chrome_tab_id = req.get("chromeTabId")
        reuse_existing = bool(req.get("reuseExisting"))
        url = req.get("url")
        raw_steps = req.get("steps")
        if raw_steps is None:
            steps: list[dict[str, Any]] = []
        elif not isinstance(raw_steps, list):
            return "Error: 'steps' must be a JSON array of step objects"
        else:
            steps = []
            for idx, s in enumerate(raw_steps):
                if not isinstance(s, dict):
                    return f"Error: step {idx + 1} must be a JSON object"
                steps.append(normalize_step_dict(s))
        for step in steps:
            if str(step.get("op") or step.get("action")).strip().lower() == "upload" or "files" in step:
                files = upload_paths(step)
                if not files or (isinstance(files, list) and not all(files)):
                    raise ValueError("File operation failed: upload requires at least one file")

        if "chromeTabId" in req:
            if type(chrome_tab_id) is not int or chrome_tab_id <= 0 or mode == "headless":
                raise ValueError("chromeTabId requires a positive integer and Chrome mode")
            if not req.get("session"):
                # Prefer this caller's handle. Never reuse t1 on the strength of its name.
                prefix = "" if agent_id == "default" else f"{agent_id}:"
                for tid, s in list(self._tabs.items()):
                    if ((tid.startswith(prefix) if prefix else ":" not in tid)
                            and s.is_extension and s._raw_page.chrome_tab_id == chrome_tab_id
                            and self._matches_chrome_filters(s, req.get("profile"), window_id)):
                        tab_id = tid
                        break
                else:
                    base = tab_id = f"{prefix}chrome-{chrome_tab_id}"
                    index = 1
                    while tab_id in self._tabs:
                        index += 1
                        tab_id = f"{base}-{index}"
            existing = self._tabs.get(tab_id)
            if existing:
                self._check_chrome_target(existing, chrome_tab_id, req.get("profile"), window_id)
            for source in (req, *steps):
                for key in ("chromeTabId", "tabId", "tab", "session", "sessionId"):
                    if key in source and str(source[key]) != str(chrome_tab_id):
                        if key in ("tab", "session") and not tab_id.isdigit() and source[key] == tab_id:
                            continue
                        raise ValueError(f"Conflicting {key} for chromeTabId={chrome_tab_id}")

        if mode == "current":
            if tab_id not in self._tabs:
                return "Error: No open shell tab. Run fmu open URL first."
            mode = "extension" if self._tabs[tab_id].is_extension else "headless"

        existing_sess = self._tabs.get(tab_id)
        explicit_session = req.get("session")
        if require_ext and (mode == "headless" or (explicit_session and existing_sess and not existing_sess.is_extension)):
            raise ValueError("Requested tab has a different mode")
        form_target = _form_target(req, steps, mode, existing_sess.last_url if existing_sess else None)
        reuse_url = str(url) if url and reuse_existing else None
        if form_target and chrome_tab_id is not None:
            # An explicit form tab is pinned by origin and document. Never navigate it.
            if not form_target["origin"] and existing:
                form_target["origin"] = normalize_target_origin(existing.last_url)
            reuse_url = form_target["origin"] if url else None
            url = None

        if len(steps) == 1 and (steps[0].get("op") or steps[0].get("action")) == "close":
            if chrome_tab_id is not None and tab_id not in self._tabs:
                return self._close_chrome_tab_inner(chrome_tab_id)
            return self._close_tab_inner(tab_id)

        while not form_target and steps and not steps[0].get("expect") and (steps[0].get("op") or steps[0].get("action")) in ("open", "goto", "navigate"):
            step_url = str(steps[0].get("url") or steps[0].get("value") or "").strip()
            if step_url:
                url = step_url
            steps = steps[1:]
        if reuse_existing and url and not reuse_url:
            reuse_url = str(url)

        restore_url = url or (self._tab_last_urls.get(tab_id) if chrome_tab_id is None else None) or "about:blank"
        if is_user_stopped():
            return USER_STOPPED_ERROR
        mb_target = _short_menubar_target(restore_url)
        mb_op = (
            str((steps[0].get("op") or steps[0].get("action") or "")).strip().lower()
            if steps and isinstance(steps[0], dict)
            else ("diff" if req.get("diff") else "snap")
        ) or "work"
        initial_prev = existing_sess.last_preview_path if existing_sess is not None else None
        initial_vw = existing_sess.last_vw if existing_sess is not None else None
        initial_vh = existing_sess.last_vh if existing_sess is not None else None
        initial_hl = (
            (not existing_sess.is_extension and not self._is_cdp_chrome)
            if existing_sess is not None
            else (mode == "headless")
        )
        notify_menubar_status(
            "working",
            surface="web",
            target=mb_target,
            op=mb_op,
            agent=self.group_title(agent_id),
            step_count=len(steps),
            preview_path=initial_prev,
            win_w=initial_vw,
            win_h=initial_vh,
            is_headless=initial_hl,
        )
        done_payload: dict[str, Any] = {
            "surface": "web",
            "target": mb_target,
            "op": mb_op,
            "agent": self.group_title(agent_id),
            "step_count": len(steps),
            "win_w": initial_vw,
            "win_h": initial_vh,
            "is_headless": initial_hl,
        }
        try:
            return self._execute_batch_core(
                req=req,
                t0=t0,
                agent_id=agent_id,
                tab_id=tab_id,
                group_name=group_name,
                group_color=group_color,
                mode=mode,
                require_ext=require_ext,
                window_filter=window_filter,
                window_id=window_id,
                chrome_tab_id=chrome_tab_id,
                form_target=form_target,
                reuse_existing=reuse_existing,
                reuse_url=reuse_url,
                url=url,
                steps=steps,
                restore_url=restore_url,
                mb_op=mb_op,
                done_payload=done_payload,
            )
        finally:
            cur_sess = self._tabs.get(tab_id)
            if cur_sess is not None and not cur_sess.is_extension:
                if self._worker_tid and threading.get_ident() != self._worker_tid:
                    self._run_sync(cur_sess.stop_playwright_screencast)
                else:
                    cur_sess.stop_playwright_screencast()
            notify_menubar_status("done", **done_payload)

    def _execute_batch_core(
        self,
        *,
        req: dict[str, Any],
        t0: float,
        agent_id: str,
        tab_id: str,
        group_name: str,
        group_color: str,
        mode: str,
        require_ext: bool,
        window_filter: str | None,
        window_id: int | None,
        chrome_tab_id: int | None,
        form_target: dict[str, Any] | None,
        reuse_existing: bool,
        reuse_url: str | None,
        url: Any,
        steps: list[dict[str, Any]],
        restore_url: str,
        mb_op: str,
        done_payload: dict[str, Any],
    ) -> str:
        options = {k: req[k] for k in ("observe", "abortOnModal") if k in req}
        if len(steps) > 1 and req.get("abortOnModal", True):
            options.update(batchId=str(time.monotonic_ns()), totalSteps=len(steps))
        needs_ext_for_req = (
            require_ext
            or chrome_tab_id is not None
            or (
                mode == "chrome"
                and os.environ.get("FMU_USE_EXTENSION", "1") != "0"
                and not self._find_chrome_devtools_ws()
                and (
                    self._is_external_url(restore_url)
                    or window_filter is not None
                    or window_id is not None
                    or reuse_existing
                )
            )
        )

        reattach_candidate = bool(
            url is None
            and chrome_tab_id is None
            and tab_id not in self._tabs
            and tab_id not in self._tab_last_urls
            and (steps or req.get("diff") is not None or req.get("query"))
        )
        if mode == "headless" and tab_id in self._tabs and self._tabs[tab_id].is_extension:
            self._close_tab_inner(tab_id)
        if (
            tab_id not in self._tabs
            or not self._is_session_alive(self._tabs[tab_id])
            or (needs_ext_for_req and not self._tabs[tab_id].is_extension)
        ):
            old_sess = self._tabs.pop(tab_id, None)
            if old_sess is not None and not old_sess.is_extension:
                try:
                    if self._worker_tid and threading.get_ident() != self._worker_tid:
                        self._run_sync(old_sess._raw_page.close)
                    else:
                        old_sess._raw_page.close()
                except _BROWSER_OPS_ERRORS:
                    pass
            active_for_pipe = [s for s in steps if (s.get("op") or s.get("action")) != "close"]
            has_pipe_boundaries = req.get("_guarded") or any(
                (
                    s.get("files") or s.get("expect")
                    or _required_wait(s)
                    or str(s.get("op") or s.get("action") or "").lower()
                    in (
                        "upload",
                        "goto",
                        "navigate",
                        "open",
                        "screenshot",
                        "viewport",
                        "setviewport",
                        "resetviewport",
                        "errors",
                        "clearerrors",
                    )
                    or (
                        str(s.get("op") or s.get("action") or "").lower()
                        in ("wait", "sleep", "delay", "settle")
                        and int(s.get("ms") or 0) >= 80
                    )
                )
                for s in active_for_pipe
            )
            pipe_req: dict[str, Any] | None = None
            if not has_pipe_boundaries and (not form_target or (url and chrome_tab_id is None)) and req.get("ocr") is not True:
                pipe_req = {
                    **options,
                    **({"expect": req["expect"]} if req.get("expect") else {}),
                    **({"formTarget": form_target} if form_target else {}),
                    **({"formBatchId": t0} if form_target or has_form_steps(active_for_pipe) else {}),
                    "agent": agent_id,
                    "steps": active_for_pipe,
                    "virtualTools": self.get_macros_for_url(restore_url),
                    "query": req.get("query") or "",
                    "diff": req.get("diff"),
                    "fullTable": req.get("fullTable", False),
                    "fullPage": bool(req.get("fullPage", False)),
                    "settle": req.get("settle", True),
                }
            eff_handoff = bool(req.get("handoff"))
            eff_keep = bool(req.get("keep")) or eff_handoff
            eff_keep_reason = str(req.get("keepReason") or ("handoff" if eff_handoff else ""))
            eff_ephemeral = bool(req.get("ephemeral"))
            eff_recycle = req.get("recycle") is not False
            sess = self._create_tab_inner(
                url=restore_url,
                mode=mode,
                session_name=group_name,
                tab_id=tab_id,
                group_color=group_color,
                window=window_filter,
                window_id=window_id,
                chrome_tab_id=chrome_tab_id,
                reuse_existing=reuse_existing,
                require_extension=require_ext,
                reattach=reattach_candidate,
                schedule_preview=False,
                initial_batch_req=pipe_req,
                ephemeral=eff_ephemeral,
                keep=eff_keep,
                keep_reason=eff_keep_reason,
                recycle=eff_recycle,
                allow_audio=req.get("audio"),
                profile=str(req["profile"]).strip() if req.get("profile") else None,
                reuse_url=reuse_url,
            )
        else:
            sess = self._tabs[tab_id]
            self._check_chrome_target(sess, chrome_tab_id, req.get("profile"), window_id, reuse_url)

            def _prepare_existing_session() -> None:
                sess.start_playwright_screencast()
                if (
                    url
                    and url != sess._raw_page.url
                    and not (reuse_existing and _url_matches_target(sess._raw_page.url, url))
                ):
                    norm_u = _normalize_nav_url(url)
                    if norm_u != sess._raw_page.url:
                        sess._intended_url = norm_u
                        sess._raw_page.goto(norm_u, wait_until="domcontentloaded", timeout=15000)
                        sess.last_url = str(getattr(sess._raw_page, "url", "") or norm_u)
                        self._tab_last_urls[tab_id] = sess.last_url
                        sess._focus_emulated = False
                        sess._runtime_ensured = False
                        sess._ocr_checked = False
                        sess._ocr_populated = False
                        sess.documented = False
                        sess._documented_agents.clear()
                        sess._last_eval_outputs.clear()
                        self._last_tab_steps.pop(tab_id, None)

            if not sess.is_extension and self._worker_tid and threading.get_ident() != self._worker_tid:
                self._run_sync(_prepare_existing_session)
            else:
                _prepare_existing_session()

        if form_target:
            if sess.is_extension:
                if form_target["tabId"] is None:
                    form_target["tabId"] = sess._raw_page.chrome_tab_id
            if not form_target["origin"]:
                form_target["origin"] = normalize_target_origin(sess.last_url)
            if not form_target["origin"]:
                raise ValueError("An HTTP(S) targetOrigin is required for this form")

        guarded = bool(req.get("_guarded")) or any(_required_wait(step) for step in steps)
        guarded_tools = req.get("_guarded_tools") or ()

        def _join_outputs(outputs: list[str]) -> str:
            if req.get("observe") == "verify" and outputs[-1].startswith("# verified ok=true") and all(
                "! errors:" not in out for out in outputs
            ):
                return outputs[-1]
            return "\n".join(outputs)

        def _run_steps(chunk: list[dict[str, Any]], document: str | None, *, more: bool = False) -> str:
            if guarded:
                _check_guard_budget(chunk)
            # Verify before sending a dependent suffix, even across uploads,
            # trusted input, navigation or a strict-CSP evaluation.
            outputs = []
            start = 0
            for end in [i + 1 for i, s in enumerate(chunk[:-1]) if s.get("expect")] + [len(chunk)]:
                part = chunk[start:end]
                final = not part or part[-1] is steps[-1]
                part_opts = dict(options)
                if part and part_opts.get("batchId"):
                    part_opts["watchOffset"] = next((i for i, st in enumerate(steps) if st is part[0]), 0)
                if not final:
                    part_opts["skipPreview"] = True
                checks = [part[-1]["expect"]] if part and part[-1].get("expect") else []
                if final and req.get("expect"):
                    checks.append(req["expect"])
                outputs.append(self._execute_batch_session(
                    sess=sess, req=req, t0=t0, agent_id=agent_id, tab_id=tab_id, mode=mode,
                    require_ext=require_ext, steps=part, mb_op=mb_op, done_payload=done_payload,
                    guarded=guarded, macro_document=document, form_target=form_target,
                    more_form_steps=more or (not final), options=part_opts, checks=checks,
                ))
                start = end
            return _join_outputs(outputs)

        def _dispatch(batch: list[dict[str, Any]], document: str | None = None) -> str:
            if guarded:
                # A literal macro's waits become known only after resolving its
                # domain and body. Check the whole batch before its first effect.
                _check_guard_budget(batch)
            # A page may defer evaluation to CDP. Never send the suffix (including
            # host actions or close) until that fallback has actually finished.
            start = 0
            outputs = []
            after_eval = False
            for i, step in enumerate(batch):
                name = _tool_name(step) if guarded_tools else ""
                if not _required_wait(step) and name not in guarded_tools:
                    # On strict pages each deferred eval must complete before the
                    # watcher can inspect the document for the next operation.
                    if guarded or options.get("batchId"):
                        is_eval = str(step.get("op") or step.get("action")).strip().lower() in ("eval", "evaluate")
                        if after_eval and ((options.get("batchId") and not guarded) or not is_eval):
                            outputs.append(_run_steps(batch[start:i], document, more=True))
                            start = i
                        after_eval = is_eval
                    continue
                after_eval = False
                if i > start:
                    outputs.append(_run_steps(batch[start:i], document, more=True))
                if is_user_stopped():
                    raise RuntimeError(USER_STOPPED_ERROR)
                if name:
                    # A just-navigated extension tab may not have run its first batch yet.
                    sess.ensure_runtime(force=sess.is_extension)
                    url, token = evaluate_page(sess._raw_page, "() => [location.href, window.__fmuStore.waitDocument]")
                    macro = next((m for m in self.get_macros_for_url(url) if m["name"] == name), None)
                    if not macro or not token:
                        raise RuntimeError("[WAIT_FAILED] macro unavailable in this document")
                    body = macro.get("guardedSteps")
                    if not body:
                        if any(_tool_name(s) for s in macro.get("steps") or []):
                            raise ValueError("[WAIT_FAILED] cannot nest guarded tools")
                        start = i
                        continue
                    _validate_guarded_macro(body)
                    if step.get("args") or step.get("arguments") or step.get("value") or step.get("text"):
                        raise ValueError("[WAIT_FAILED] guarded macros require literal steps")
                    outputs.append(_dispatch(body, token))
                else:
                    self._require_condition(sess, step, agent_id, tab_id, document)
                    self._record_tab_steps(tab_id, [step])
                    if step.get("expect"):
                        outputs.append(_run_steps([{"op": "expect", "expect": step["expect"]}], document))
                start = i + 1
            if start < len(batch) or not outputs or _required_wait(batch[-1]):
                outputs.append(_run_steps(batch[start:], document))
            return _join_outputs(outputs)

        def _run_batch_locked() -> str:
            with sess._exec_lock:
                try:
                    return _dispatch(steps)
                except _BatchHalt as halt:
                    return str(halt)

        if not sess.is_extension and self._worker_tid and threading.get_ident() != self._worker_tid:
            return self._run_sync(_run_batch_locked)
        return _run_batch_locked()

    def _require_condition(
        self, sess: BrowserTabSession, step: dict[str, Any], agent_id: str, tab_id: str,
        macro_document: str | None = None,
    ) -> None:
        if is_user_stopped():
            raise RuntimeError(USER_STOPPED_ERROR)
        if step.get("optional"):
            raise ValueError("[WAIT_FAILED] waitFor cannot be both required and optional")
        if step.get("readValue") or "changeJs" in step or "changeExpr" in step:
            raise ValueError("[WAIT_FAILED] use a single JS predicate for a required waitFor")
        for key in ("anyText", "text"):
            value = step.get(key)
            if key == "anyText" and value is not None and not isinstance(value, list):
                raise ValueError("[WAIT_FAILED] anyText requires a list of conditions")
            if isinstance(value, list) and (not value or any(not isinstance(x, str) or not x.strip() for x in value)):
                raise ValueError("[WAIT_FAILED] required waitFor needs nonempty text conditions")
        js_keys = ("js", "expr")
        other_keys = (
            "target", "uid", "ref", "name", "value", "text", "anyText", "selector", "url",
            "textGone", "selectorGone", "captchaClear", "captcha_clear",
        )
        js_count = sum(bool(step.get(k)) for k in js_keys)
        has_other = any(str(step.get(k) or "").strip() for k in other_keys) or (
            isinstance(step.get("gone"), str) and step["gone"].strip()
        )
        if not (js_count or has_other):
            raise ValueError("[WAIT_FAILED] required waitFor needs a condition")
        # Strict-policy fallback evaluates just one JS expression, not sibling conditions.
        if js_count and (has_other or step.get("failOn") or step.get("abortOn") or js_count > 1):
            raise ValueError("[WAIT_FAILED] use a single JS predicate for a required waitFor")
        sess.ensure_runtime()
        _check_guard_budget([step])
        res = self._eval_batch_handling_navigation(
            sess, {"agent": agent_id, "steps": [step], "skipSnapshot": True, "defaultCaptchaHandoff": False,
                   "guarded": True, "returnRawEval": True, "macroDocument": macro_document},
            tab_id=tab_id,
        )
        self._handle_eval_escalations(sess, res, agent_id=agent_id, skip_snapshot=True)
        _confirmed_wait(sess, res)

    def _execute_batch_session(
        self,
        *,
        sess: BrowserTabSession,
        req: dict[str, Any],
        t0: float,
        agent_id: str,
        tab_id: str,
        mode: str,
        require_ext: bool,
        steps: list[dict[str, Any]],
        mb_op: str,
        done_payload: dict[str, Any],
        guarded: bool = False,
        macro_document: str | None = None,
        form_target: dict[str, Any] | None = None,
        more_form_steps: bool = False,
        options: dict[str, Any] | None = None,
        checks: list[dict[str, Any]] | None = None,
    ) -> str:
        guard_options = dict(options or {})
        if not _preview_enabled():
            guard_options["skipPreview"] = True
        if guarded:
            guard_options["guarded"] = True
        if form_target or has_form_steps(req.get("steps") or []):
            guard_options["formBatchId"] = t0
            guard_options["moreFormSteps"] = more_form_steps
        if form_target:
            guard_options["formTarget"] = form_target
        if macro_document:
            guard_options["macroDocument"] = macro_document
        sess.touch()
        sess.enable_background_focus_emulation()
        sess.preview_agent = agent_id
        sess.start_playwright_screencast()
        sess.ensure_runtime()
        tab_attach_ms = (time.perf_counter() - t0) * 1000.0
        in_page_wall_ms = 0.0
        nav_wait_ms = 0.0
        in_page_exec_ms = 0.0
        in_page_settle_ms = 0.0
        in_page_snap_ms = 0.0
        in_page_total_js_ms = 0.0
        escalation_ms = 0.0
        ocr_ms = 0.0
        fixed_wait_ms = 0.0
        all_escalations: list[str] = []

        def _accum_in_page(r: Any, dt_ms: float) -> None:
            nonlocal in_page_wall_ms, nav_wait_ms, in_page_exec_ms, in_page_settle_ms, in_page_snap_ms, in_page_total_js_ms
            in_page_wall_ms += dt_ms
            if isinstance(r, dict):
                if replan := r.get("needs_replan"):
                    line = (f'# replan_needed at_step={replan["at_step"]}/{replan["total"]} '
                            f'completed={replan["completed"]} reason="{replan["reason"]}" ms={replan["ms"]}')
                    record_perf_event({
                        "surface": "web", "bridge": "mv3" if sess.is_extension else "playwright",
                        "replan_aborts": 1, "expect_verified": 0,
                        "step_count": replan["completed"], "target": sanitize_url_target(sess.last_url),
                        "timings_ms": {"total": round((time.perf_counter() - t0) * 1000, 2),
                                       "replan": replan["ms"]},
                    })
                    raise _BatchHalt("\n".join([line, *r.get("lines", [])]))
                nav_wait_ms += float(r.get("navWaitMs") or 0.0)
                tm = r.get("timings")
                if isinstance(tm, dict):
                    in_page_exec_ms += float(tm.get("execMs") or 0.0)
                    in_page_settle_ms += float(tm.get("settleMs") or 0.0)
                    in_page_snap_ms += float(tm.get("snapMs") or 0.0)
                    in_page_total_js_ms += float(tm.get("totalInPageMs") or 0.0)
                for esc_item in (r.get("escalations") or []):
                    if isinstance(esc_item, dict) and esc_item.get("reason"):
                        reason = str(esc_item["reason"])
                        if reason == "eval_csp" and esc_item.get("cached"):
                            reason = "eval_csp_cached"
                        all_escalations.append(reason)

        active_steps = [
            s for s in steps if (s.get("op") or s.get("action")) != "close"
        ]
        recordable_steps = [
            s
            for s in active_steps
            if str(s.get("op") or s.get("action") or "").lower()
            not in (
                "snapshot",
                "diff",
                "webmcp",
                "calltool",
                "screenshot",
                "viewport",
                "setviewport",
                "resetviewport",
                "errors",
                "clearerrors",
            )
        ]
        if recordable_steps:
            self._record_tab_steps(tab_id, recordable_steps)
            if sess._net_capture_active:
                input_vals = [
                    str(st.get("value") if st.get("value") is not None else st.get("text") or "").strip()
                    for st in recordable_steps
                    if str(st.get("op") or st.get("action") or "").lower() in ("fill", "set", "type", "select")
                ]
                input_vals = [v for v in input_vals if v]
                with sess._net_capture_lock:
                    sess._net_action_seq += 1
                    sess._net_action_log.append(
                        {
                            "action_seq": sess._net_action_seq,
                            "ts": time.time(),
                            "ops": [str(st.get("op") or st.get("action") or "") for st in recordable_steps],
                            "input_values": input_vals,
                        }
                    )

        virtual_tools = self.get_macros_for_url(sess.last_url)

        full_page = bool(req.get("fullPage", False))
        explicit_ocr = bool(
            req.get("ocr") is True
            or any(str(s.get("op") or s.get("action") or "").lower() == "ocr" for s in active_steps)
        )
        has_mutating_steps = any(
            str(s.get("op") or s.get("action") or "").lower()
            not in ("wait", "sleep", "delay", "settle", "waitfor", "wait_for", "waituntil", "text", "readtext", "readmain", "errors", "clearerrors")
            for s in active_steps
        )

        if req.get("ocr") is not False and (
            explicit_ocr
            or (
                has_mutating_steps
                and not sess._ocr_checked
                and not sess._ocr_populated
                and getattr(sess, "_prefetched_batch", None) is None
            )
        ):
            t_ocr0 = time.perf_counter()
            sess._ocr_checked = True
            try:
                if explicit_ocr:
                    has_canvas = bool(
                        evaluate_page(sess._raw_page, "() => document.querySelectorAll('canvas').length > 0")
                    )
                else:
                    has_canvas = bool(
                        evaluate_page(
                            sess._raw_page,
                            "() => document.querySelectorAll('canvas').length > 0 && document.querySelectorAll(\"button, a[href], input, select, textarea, [role='button'], [role='link']\").length <= 8"
                        )
                    )
            except (TypeError, AttributeError, KeyError):
                raise
            except _BROWSER_OPS_ERRORS:
                has_canvas = False
            if has_canvas:
                self._sync_canvas_ocr(sess, explicit_ocr=(req.get("ocr") is True))
            ocr_ms += (time.perf_counter() - t_ocr0) * 1000.0

        meta_lines: list[str] = []
        boundary_indices = [
            idx
            for idx, s in enumerate(active_steps)
            if (
                s.get("files")
                or str(s.get("op") or s.get("action") or "").lower()
                in (
                    "upload",
                    "goto",
                    "navigate",
                    "open",
                    "screenshot",
                    "viewport",
                    "setviewport",
                    "resetviewport",
                    "errors",
                    "clearerrors",
                )
                or (
                    str(s.get("op") or s.get("action") or "").lower()
                    in ("wait", "sleep", "delay", "settle")
                    and int(s.get("ms") or 0) >= 80
                )
            )
        ]

        navigated_in_batch = False
        viewport_changed_in_batch = False
        if boundary_indices:
            last_idx = 0
            combined_errors: list[str] = []
            combined_evals: list[str] = []
            res: dict[str, Any] = {}
            had_pre_on_current_page = False
            initial_batch_url = str(getattr(sess._raw_page, "url", "") or sess.last_url or "")
            for b_idx in boundary_indices:
                if is_user_stopped():
                    return USER_STOPPED_ERROR
                b_step = active_steps[b_idx]
                b_op = str(b_step.get("op") or b_step.get("action") or "").lower()
                if b_op in ("wait", "sleep", "delay", "settle"):
                    pre_steps = active_steps[last_idx:b_idx]
                    if pre_steps:
                        t_ip0 = time.perf_counter()
                        res = self._eval_batch_handling_navigation(
                            sess,
                            {
                                **guard_options,
                                "agent": agent_id,
                                "steps": pre_steps,
                                "virtualTools": virtual_tools,
                                "query": req.get("query") or "",
                                "diff": req.get("diff"),
                                "fullTable": req.get("fullTable", False),
                                "fullPage": full_page,
                                "settle": False,
                                "skipSnapshot": True,
                            },
                            tab_id=tab_id,
                        )
                        _accum_in_page(res, (time.perf_counter() - t_ip0) * 1000.0)
                        t_esc0 = time.perf_counter()
                        self._handle_eval_escalations(
                            sess,
                            res,
                            agent_id=agent_id,
                            query=req.get("query") or "",
                            full_table=bool(req.get("fullTable", False)),
                            full_page=full_page,
                            skip_snapshot=True,
                        )
                        escalation_ms += (time.perf_counter() - t_esc0) * 1000.0
                        combined_errors.extend(res.get("errors") or [])
                        combined_evals.extend(res.get("evalOutputs") or [])
                        if res.get("didNavigate"):
                            navigated_in_batch = True
                            had_pre_on_current_page = False
                        else:
                            had_pre_on_current_page = True
                    wait_ms = int(b_step.get("ms") or 30)
                    t_wait0 = time.perf_counter()
                    slept = interruptible_sleep(wait_ms / 1000.0)
                    fixed_wait_ms += (time.perf_counter() - t_wait0) * 1000.0
                    if not slept:
                        return USER_STOPPED_ERROR
                    if not sess.is_extension and not sess._raw_page.is_closed():
                        try:
                            sess._raw_page.wait_for_load_state("domcontentloaded", timeout=5000)
                        except _BROWSER_OPS_ERRORS:
                            pass
                        cur_u = str(getattr(sess._raw_page, "url", "") or "")
                        if cur_u and cur_u != initial_batch_url:
                            sess.last_url = cur_u
                            self._tab_last_urls[tab_id] = cur_u
                            if not _same_origin_and_path(initial_batch_url, cur_u):
                                navigated_in_batch = True
                                had_pre_on_current_page = False
                                sess._focus_emulated = False
                                sess._runtime_ensured = False
                                sess._ocr_checked = False
                        sess.enable_background_focus_emulation()
                        sess.ensure_runtime()
                elif b_op in ("goto", "navigate", "open"):
                    pre_steps = active_steps[last_idx:b_idx]
                    if pre_steps:
                        t_ip0 = time.perf_counter()
                        res = self._eval_batch_handling_navigation(
                            sess,
                            {
                                **guard_options,
                                "agent": agent_id,
                                "steps": pre_steps,
                                "virtualTools": virtual_tools,
                                "query": req.get("query") or "",
                                "diff": req.get("diff"),
                                "fullTable": req.get("fullTable", False),
                                "fullPage": full_page,
                                "settle": True,
                                "skipSnapshot": True,
                            },
                            tab_id=tab_id,
                        )
                        _accum_in_page(res, (time.perf_counter() - t_ip0) * 1000.0)
                        t_esc0 = time.perf_counter()
                        self._handle_eval_escalations(
                            sess,
                            res,
                            agent_id=agent_id,
                            query=req.get("query") or "",
                            full_table=bool(req.get("fullTable", False)),
                            full_page=full_page,
                            skip_snapshot=True,
                        )
                        escalation_ms += (time.perf_counter() - t_esc0) * 1000.0
                        combined_errors.extend(res.get("errors") or [])
                        combined_evals.extend(res.get("evalOutputs") or [])
                    raw_nav_url = str(b_step.get("url") or b_step.get("value") or "").strip()
                    nav_url = _normalize_nav_url(raw_nav_url) if raw_nav_url else ""
                    if nav_url and nav_url != sess._raw_page.url:
                        t_nav0 = time.perf_counter()
                        if not sess.is_extension and not self._is_cdp_chrome and mode == "chrome" and self._is_external_url(nav_url):
                            self._should_use_extension_bridge(mode, require_extension=require_ext, url=nav_url)
                        sess._intended_url = nav_url
                        sess._raw_page.goto(nav_url, wait_until="domcontentloaded", timeout=15000)
                        sess.last_url = str(getattr(sess._raw_page, "url", "") or nav_url)
                        self._tab_last_urls[tab_id] = sess.last_url
                        sess._focus_emulated = False
                        sess._runtime_ensured = False
                        sess._ocr_checked = False
                        sess._ocr_populated = False
                        sess.enable_background_focus_emulation()
                        sess.ensure_runtime()
                        tab_attach_ms += (time.perf_counter() - t_nav0) * 1000.0
                        virtual_tools = self.get_macros_for_url(sess.last_url)
                        had_pre_on_current_page = False
                        navigated_in_batch = True
                elif b_op in ("screenshot", "viewport", "setviewport", "resetviewport", "errors", "clearerrors"):
                    pre_steps = active_steps[last_idx:b_idx]
                    if pre_steps:
                        t_ip0 = time.perf_counter()
                        res = self._eval_batch_handling_navigation(
                            sess,
                            {
                                **guard_options,
                                "agent": agent_id,
                                "steps": pre_steps,
                                "virtualTools": virtual_tools,
                                "query": req.get("query") or "",
                                "diff": req.get("diff"),
                                "fullTable": req.get("fullTable", False),
                                "fullPage": full_page,
                                "settle": True,
                                "skipSnapshot": True,
                            },
                            tab_id=tab_id,
                        )
                        _accum_in_page(res, (time.perf_counter() - t_ip0) * 1000.0)
                        t_esc0 = time.perf_counter()
                        self._handle_eval_escalations(
                            sess,
                            res,
                            agent_id=agent_id,
                            query=req.get("query") or "",
                            full_table=bool(req.get("fullTable", False)),
                            full_page=full_page,
                            skip_snapshot=True,
                        )
                        escalation_ms += (time.perf_counter() - t_esc0) * 1000.0
                        combined_errors.extend(res.get("errors") or [])
                        combined_evals.extend(res.get("evalOutputs") or [])
                        if res.get("didNavigate"):
                            navigated_in_batch = True
                            had_pre_on_current_page = False
                        else:
                            had_pre_on_current_page = True
                    if macro_document:
                        current = evaluate_page(
                            sess._raw_page,
                            "() => !window.__fmuStore?.navigating && window.__fmuStore?.waitDocument"
                        )
                        if current != macro_document:
                            raise RuntimeError("[WAIT_FAILED] guarded macro interrupted by navigation")
                    t_esc0 = time.perf_counter()
                    try:
                        if b_op == "screenshot":
                            raw_shot_path = b_step.get("path") or b_step.get("file") or b_step.get("value")
                            shot_fp = bool(b_step.get("fullPage") or b_step.get("full_page"))
                            saved_p, sw, sh = sess.capture_screenshot(
                                path=str(raw_shot_path) if raw_shot_path else None,
                                full_page=shot_fp,
                            )
                            meta_lines.append(f'# screenshot path="{saved_p}" size={sw}x{sh}')
                        elif b_op in ("viewport", "setviewport", "resetviewport"):
                            vw_new, vh_new = sess.set_viewport(
                                width=b_step.get("width"),
                                height=b_step.get("height"),
                                scale=float(b_step.get("scale") or b_step.get("deviceScaleFactor") or 1.0),
                                mobile=b_step.get("mobile"),
                                reset=bool(b_step.get("reset") or b_op == "resetviewport"),
                            )
                            meta_lines.append(f"# viewport size={vw_new}x{vh_new}")
                            viewport_changed_in_batch = True
                        elif b_op == "errors":
                            combined_evals.append(
                                json.dumps(sess.get_diagnostics(clear=bool(b_step.get("clear"))), ensure_ascii=False)
                            )
                        elif b_op == "clearerrors":
                            sess.clear_diagnostics()
                    except _RPC_OR_IO_ERRORS as host_exc:
                        if macro_document:
                            raise RuntimeError(f"[WAIT_FAILED] guarded macro interrupted: {host_exc}") from host_exc
                        combined_errors.append(f"step {b_idx + 1} ({b_op}): {host_exc}")
                    escalation_ms += (time.perf_counter() - t_esc0) * 1000.0
                else:
                    pre_steps = active_steps[last_idx : b_idx + 1]
                    t_ip0 = time.perf_counter()
                    captcha_overrides: dict[str, Any] = {}
                    if req.get("defaultCaptchaHandoff") is not None:
                        captcha_overrides["defaultCaptchaHandoff"] = bool(req.get("defaultCaptchaHandoff"))
                    if req.get("captchaSolverAvailable") is not None:
                        captcha_overrides["captchaSolverAvailable"] = bool(req.get("captchaSolverAvailable"))
                    res = self._eval_batch_handling_navigation(
                        sess,
                        {
                            **guard_options,
                            "agent": agent_id,
                            "steps": pre_steps,
                            "virtualTools": virtual_tools,
                            "query": req.get("query") or "",
                            "diff": req.get("diff"),
                            "fullTable": req.get("fullTable", False),
                            "fullPage": full_page,
                            "settle": False,
                            "skipSnapshot": True,
                            **captcha_overrides,
                        },
                        tab_id=tab_id,
                    )
                    _accum_in_page(res, (time.perf_counter() - t_ip0) * 1000.0)
                    t_esc0 = time.perf_counter()
                    self._handle_eval_escalations(
                        sess,
                        res,
                        agent_id=agent_id,
                        query=req.get("query") or "",
                        full_table=bool(req.get("fullTable", False)),
                        full_page=full_page,
                        skip_snapshot=True,
                    )
                    combined_errors.extend(res.get("errors") or [])
                    combined_evals.extend(res.get("evalOutputs") or [])
                    if combined_errors:
                        raise RuntimeError("File operation failed: " + "; ".join(map(str, combined_errors)))
                    file_esc = next((e for e in reversed(res.get("escalations") or [])
                                     if e.get("reason") == "file_input"), None)
                    if not file_esc or not file_esc.get("uid"):
                        target = b_step.get("target") or b_step.get("uid") or b_step.get("selector") or ""
                        raise RuntimeError(
                            f'File operation failed: no <input type="file"> resolved for target {target!r}; '
                            'refusing to fall back to an unrelated input[type="file"]'
                        )
                    if not file_esc.get("handled"):
                        _upload_files(sess, file_esc["uid"], upload_paths(b_step))
                    escalation_ms += (time.perf_counter() - t_esc0) * 1000.0
                    had_pre_on_current_page = True
                last_idx = b_idx + 1
                if guard_options.get("batchId"):
                    guard_options["watchOffset"] = (options or {}).get("watchOffset", 0) + last_idx

            if is_user_stopped():
                return USER_STOPPED_ERROR
            cur_post_url = str(getattr(sess._raw_page, "url", "") or sess.last_url or "")
            if (
                cur_post_url
                and initial_batch_url
                and cur_post_url != initial_batch_url
                and not _same_origin_and_path(initial_batch_url, cur_post_url)
            ):
                navigated_in_batch = True
            post_steps = active_steps[last_idx:]
            t_ip0 = time.perf_counter()
            captcha_overrides2: dict[str, Any] = {}
            if req.get("defaultCaptchaHandoff") is not None:
                captcha_overrides2["defaultCaptchaHandoff"] = bool(req.get("defaultCaptchaHandoff"))
            if req.get("captchaSolverAvailable") is not None:
                captcha_overrides2["captchaSolverAvailable"] = bool(req.get("captchaSolverAvailable"))
            res = self._eval_batch_handling_navigation(
                sess,
                {
                    **guard_options,
                    "agent": agent_id,
                    "steps": post_steps,
                    **({"expect": checks[0]} if checks else {}),
                    "virtualTools": self.get_macros_for_url(sess.last_url) if navigated_in_batch else virtual_tools,
                    "query": req.get("query") or "",
                    "diff": False if (navigated_in_batch or (viewport_changed_in_batch and req.get("diff") is None)) else req.get("diff"),
                    "fullTable": req.get("fullTable", False),
                    "fullPage": full_page,
                    "settle": req.get("settle", True),
                    "hadPreSteps": had_pre_on_current_page or bool(post_steps),
                    "expectedViewportWidth": sess.last_vw if sess._custom_viewport else None,
                    "intendedUrl": sess._intended_url,
                    **captcha_overrides2,
                },
                tab_id=tab_id,
            )
            _accum_in_page(res, (time.perf_counter() - t_ip0) * 1000.0)
            if res.get("didNavigate"):
                navigated_in_batch = True
            t_esc0 = time.perf_counter()
            self._handle_eval_escalations(
                sess,
                res,
                agent_id=agent_id,
                query=req.get("query") or "",
                full_table=bool(req.get("fullTable", False)),
                full_page=full_page,
                skip_snapshot=False,
            )
            res["errors"] = combined_errors + (res.get("errors") or [])
            res["evalOutputs"] = combined_evals + (res.get("evalOutputs") or [])
        else:
            if is_user_stopped():
                return USER_STOPPED_ERROR
            prefetched = getattr(sess, "_prefetched_batch", None)
            prefetched_err = getattr(sess, "_prefetched_batch_error", None)
            sess._prefetched_batch = None
            sess._prefetched_batch_error = None
            if prefetched_err:
                raise RuntimeError(str(prefetched_err))
            if isinstance(prefetched, tuple) and len(prefetched) == 2 and isinstance(prefetched[0], dict):
                res, pref_rpc_ms = prefetched
                if form_target or has_form_steps(active_steps):
                    _check_form_result(res)
                if res.get("url"):
                    sess._raw_page.url = str(res["url"])
                if "title" in res:
                    sess._raw_page.title = str(res.get("title") or "")
                tm_pref = res.get("timings") if isinstance(res.get("timings"), dict) else {}
                js_pref_ms = float(tm_pref.get("totalInPageMs") or 0.0)
                nav_pref_ms = float(res.get("navWaitMs") or 0.0)
                tab_attach_ms = max(0.0, tab_attach_ms - js_pref_ms - nav_pref_ms)
                _accum_in_page(res, js_pref_ms + nav_pref_ms + min(25.0, pref_rpc_ms * 0.1))
                # The extension ran this batch during navigation, so a CAPTCHA solver
                # escalation (local vision / solver service) still needs the host.
                cont = self._captcha_continuation(sess, res, list(active_steps), tab_id=tab_id)
                if cont is not None:
                    rem_steps, report_line = cont
                    t_ip0 = time.perf_counter()
                    res_cont = self._eval_batch_handling_navigation(
                        sess,
                        {
                            **guard_options,
                            "agent": agent_id,
                            "steps": rem_steps,
                            "stepOffset": int(res.get("nextStepIndex") or 0),
                            "hadPreSteps": True,
                            "virtualTools": virtual_tools,
                            "query": req.get("query") or "",
                            "diff": False,
                            "fullTable": req.get("fullTable", False),
                            "fullPage": full_page,
                            "settle": req.get("settle", True),
                            "intendedUrl": sess._intended_url,
                        },
                        tab_id=tab_id,
                    )
                    _accum_in_page(res_cont, (time.perf_counter() - t_ip0) * 1000.0)
                    for key in ("errors", "evalOutputs", "rawEvalValues", "escalations"):
                        mid = [report_line] if key == "evalOutputs" else []
                        res_cont[key] = list(res.get(key) or []) + mid + list(res_cont.get(key) or [])
                    res = res_cont
            else:
                t_ip0 = time.perf_counter()
                captcha_overrides3: dict[str, Any] = {}
                if req.get("defaultCaptchaHandoff") is not None:
                    captcha_overrides3["defaultCaptchaHandoff"] = bool(req.get("defaultCaptchaHandoff"))
                if req.get("captchaSolverAvailable") is not None:
                    captcha_overrides3["captchaSolverAvailable"] = bool(req.get("captchaSolverAvailable"))
                res = self._eval_batch_handling_navigation(
                    sess,
                    {
                        **guard_options,
                        "agent": agent_id,
                        "steps": active_steps,
                        **({"expect": checks[0]} if checks else {}),
                        "virtualTools": virtual_tools,
                        "query": req.get("query") or "",
                        "diff": req.get("diff"),
                        "fullTable": req.get("fullTable", False),
                        "fullPage": full_page,
                        "settle": req.get("settle", True),
                        "expectedViewportWidth": sess.last_vw if sess._custom_viewport else None,
                    "intendedUrl": sess._intended_url,
                        **captcha_overrides3,
                    },
                    tab_id=tab_id,
                )
                _accum_in_page(res, (time.perf_counter() - t_ip0) * 1000.0)
            if res.get("didNavigate"):
                navigated_in_batch = True
            t_esc0 = time.perf_counter()
            self._handle_eval_escalations(
                sess,
                res,
                agent_id=agent_id,
                query=req.get("query") or "",
                full_table=bool(req.get("fullTable", False)),
                full_page=full_page,
                skip_snapshot=False,
            )
            post_steps = active_steps

        if not sess.is_extension:
            for esc in res.get("escalations") or []:
                if not isinstance(esc, dict) or esc.get("reason") != "file_input" or esc.get("handled"):
                    continue
                uid = str(esc.get("uid") or "").strip()
                index = int(esc.get("step") or 1) - 1
                files = upload_paths(post_steps[index]) if 0 <= index < len(post_steps) else None
                if not uid or not files:
                    raise RuntimeError("File operation failed: missing input or file path")
                _upload_files(sess, uid, files)
                esc["handled"] = True
        escalation_ms += (time.perf_counter() - t_esc0) * 1000.0

        if is_user_stopped():
            return USER_STOPPED_ERROR
        sess._ocr_checked = True

        captcha_info = res.get("captcha") if isinstance(res, dict) else None
        captcha_detected = (
            isinstance(captcha_info, dict)
            and bool(captcha_info.get("detected"))
            and bool(captcha_info.get("humanRequired", True))
        )
        captcha_handoff_line: str | None = None
        if captcha_detected:
            cap_kind = str(captcha_info.get("kind") or "captcha")
            cap_reason = f"captcha_handoff:{cap_kind}"
            if not sess.keep or str(sess.keep_reason or "").startswith("captcha_handoff:"):
                try:
                    self._set_tab_keep_inner(
                        tab_id,
                        keep=True,
                        reason=cap_reason,
                        ephemeral=False,
                        keep_ttl_sec=int(get_tab_cleanup_policy()["keepTtlSec"]),
                    )
                except _RPC_OR_IO_ERRORS:
                    sess.keep = True
                    sess.keep_reason = cap_reason
                    sess.ephemeral = False
            has_wait_handoff_error = any(
                "CAPTCHA still unsolved" in str(err) or "CAPTCHA human handoff required" in str(err)
                for err in (res.get("errors") or [])
            )
            if "bot_challenge" not in all_escalations:
                all_escalations.append("bot_challenge")
            explicit_captcha_status = any(
                str(st.get("op") or st.get("action") or "").lower()
                in ("captchastatus", "captcha_status", "detectcaptcha", "detect_captcha", "inspectcaptcha", "inspect_captcha")
                for st in active_steps
                if isinstance(st, dict)
            )
            if not has_wait_handoff_error and not explicit_captcha_status:
                cap_host = str(captcha_info.get("host") or "local-page")
                cap_path = str(captcha_info.get("path") or "")
                captcha_handoff_line = (
                    f"! captcha_handoff: {cap_kind} at {cap_host}{cap_path}; tab pinned for same-session solving — do not refresh, replace, or close it. "
                    "Stay autonomous: run tab.solveCaptcha({timeoutMs:60000}) in this tab; reCAPTCHA grids come back as a screenshot to answer with tab.captchaTiles. "
                    "Only if that fails, the user may finish it visibly in the pinned tab; resume with tab.waitForCaptchaClear(120000)."
                )

        canvases_found = res.get("canvases") if isinstance(res.get("canvases"), list) else []
        non_ocr_dom_count = max(0, int(res.get("count") or 0) - len(sess._last_ocr_items or []))
        should_auto_ocr = bool(
            explicit_ocr
            or (
                non_ocr_dom_count <= 8
                and any(
                    isinstance(c, dict) and int(c.get("w") or 0) >= 60 and int(c.get("h") or 0) >= 28
                    for c in canvases_found
                )
            )
        )
        if (
            req.get("ocr") is not False
            and canvases_found
            and should_auto_ocr
            and (has_mutating_steps or not sess._ocr_populated or explicit_ocr)
        ):
            t_ocr1 = time.perf_counter()
            new_ocr = self._sync_canvas_ocr(sess, res.get("canvases"), explicit_ocr=(req.get("ocr") is True))
            try:
                refreshed = evaluate_page(
                    sess._raw_page,
                    "opts => window.__fmu.refreshAfterOcr(opts)",
                    {
                        "agent": agent_id,
                        "ocrTargets": new_ocr,
                        "query": req.get("query") or "",
                        "fullTable": req.get("fullTable", False),
                        "fullPage": full_page,
                        "useDiff": bool(res.get("useDiff")),
                    },
                )
                if isinstance(refreshed, dict):
                    res["crc"] = refreshed.get("crc", res.get("crc"))
                    res["seq"] = refreshed.get("seq", res.get("seq"))
                    res["count"] = refreshed.get("count", res.get("count"))
                    res["lines"] = refreshed.get("lines", res.get("lines"))
            except _BROWSER_OPS_ERRORS:
                pass
            ocr_ms += (time.perf_counter() - t_ocr1) * 1000.0

        if sess._raw_page and not sess._raw_page.is_closed() and sess._raw_page.url:
            sess.last_url = sess._raw_page.url
            self._tab_last_urls[tab_id] = sess._raw_page.url
        if isinstance(res, dict) and "title" in res:
            sess.last_title = str(res.get("title") or "")
            self._tab_last_titles[tab_id] = sess.last_title

        cur_info = res.get("cursor") or {}
        if cur_info and cur_info.get("uid"):
            self.cursors[agent_id] = {
                "agent": agent_id,
                "surface": "web",
                "target": sess.tab_id,
                "group": sess.group_name,
                "color": sess.group_color,
                "uid": cur_info.get("uid", ""),
                "label": cur_info.get("label", ""),
                "x": int(cur_info.get("x", 0)),
                "y": int(cur_info.get("y", 0)),
                "op": cur_info.get("op", ""),
            }

        receipt = None
        verified = 0
        if checks and not res.get("errors") and not captcha_handoff_line:
            for spec in checks:
                js = spec.get("js", "").strip().rstrip(";")
                predicate = f"async () => (\n{js}\n)" if js else "null"
                verdict = res.pop("verdict", None)
                if not verdict:
                    verdict = sess._raw_page.evaluate(f"spec => window.__fmu.verify(spec, {predicate})", spec)
                if not verdict["ok"]:
                    receipt = f'# verified ok=false missing={verdict["missing"]} ms={verdict["ms"]}'
                    res.setdefault("errors", []).append(f'expect mismatch: {verdict["missing"]}')
                    if req.get("observe") in ("header", "verify", "none") and not res.get("lines"):
                        snap = sess._raw_page.evaluate("req => window.__fmu.executeBatch(req)", {
                            "agent": agent_id, "steps": [], "diff": False, "skipPreview": True,
                        })
                        res.update({k: snap[k] for k in ("lines", "count", "crc", "seq") if k in snap})
                    break
                receipt = f'# verified ok=true matched={verdict["matched"]} ms={verdict["ms"]}'
                verified += 1
        failed = bool(checks and verified != len(checks))
        if not failed and any((s.get("op") or s.get("action")) == "close" for s in steps):
            self._close_tab_inner(tab_id)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        has_move = any((s.get("op") or s.get("action") or "").lower() in ("move", "hover", "cursor", "point") for s in active_steps)
        header = f'# web tab={sess.tab_id} group="{sess.group_name}"'
        if sess.is_extension:
            header += ' bridge="mv3"'
            if getattr(sess._raw_page, "window_id", None) is not None:
                header += f' window={sess._raw_page.window_id}'
        if agent_id != "default":
            header += f' agent="{agent_id}"'
        if (agent_id != "default" or has_move) and cur_info.get("uid"):
            header += f' cursor={cur_info["uid"]}@({cur_info.get("x", 0)},{cur_info.get("y", 0)})'
        # [4.8] Deterministic jitter-free snapshot header by default (keeps ms= in perf logs / includeTiming=True)
        header += (
            f' els={res.get("count", 0)} crc={res.get("crc", "")} '
            f'seq={res.get("seq", 0)}'
        )
        if req.get("includeTiming"):
            header += f' ms={elapsed_ms:.1f}'
        if req.get("bounds"):
            header += f' vp={res.get("vw") or sess.last_vw}x{res.get("vh") or sess.last_vh}'
        if res.get("webMcpTools"):
            header += f' webmcp={json.dumps(res["webMcpTools"])}'
        if isinstance(res.get("webMcpCatalog"), dict) and res["webMcpCatalog"].get("tools"):
            meta_lines.append(
                "<untrusted-webmcp-tools>"
                + json.dumps(res["webMcpCatalog"]["tools"], ensure_ascii=False)
                + "</untrusted-webmcp-tools>"
            )
        compact_receipt = (
            (req.get("observe") == "verify" and receipt and not failed)
            or (req.get("observe") == "none" and not failed)
        )
        if not compact_receipt and sess.last_url and str(sess.last_url).startswith(("http://", "https://")):
            try:
                from fmu.headlessify import get_sites_dir, load_adapter, is_sensitive_host, normalize_domain

                # A miss scans every site file. Reuse it until another host or
                # a newly published adapter changes the directory.
                sites = get_sites_dir()
                key = (normalize_domain(sess.last_url), sites, sites.stat().st_mtime_ns)
                h_adapter = None
                first_lookup = key != self._last_adapter_miss
                if first_lookup:
                    h_adapter = load_adapter(sess.last_url, sites_dir=sites)
                    self._last_adapter_miss = key if h_adapter is None else None
                if h_adapter and isinstance(h_adapter.get("actions"), dict):
                    verified_acts = [
                        k for k, v in sorted(h_adapter["actions"].items())
                        if isinstance(v, dict) and v.get("verified")
                    ]
                    if verified_acts:
                        header += f' headless_site="{h_adapter["site"]}" headless_actions={json.dumps(verified_acts[:6])}'
                    if verified_acts or any(a.get("compiled") for a in h_adapter["actions"].values()):
                        header += f' site_cli="fmu site show {h_adapter["site"]}"'
                elif first_lookup and key[0] and not is_sensitive_host(key[0]):
                    from fmu.site_registry import bundled_install_slug

                    bundled_slug = bundled_install_slug(key[0])
                    if bundled_slug:
                        header += f' site_available="fmu site install {bundled_slug}"'
                    else:
                        header += f' site_cli="fmu learn https://{key[0]}/"'
            except OSError:
                pass
        if not compact_receipt and ((agent_id not in sess._documented_agents and not sess.documented) or req.get("showDocs")):
            header += "\n# api: click(uid|text), fill(uid,val), select(uid,val), move(uid|text), press(key), waitFor(text|sel), waitForCaptchaClear(), captchaStatus(), wait(ms), text(sel?), eval(code), fetch(url,opts?), screenshot(path?,fullPage?), setViewport(w,h), layoutAudit(widths?), errors(), callTool(name,args), saveMacro(name,steps), diff(), snapshot(full=True)"
            sess.documented = True
            sess._documented_agents.add(agent_id)

        out = [header]
        if meta_lines:
            out.extend(meta_lines)
        if res.get("errors"):
            out.append("! errors: " + "; ".join(res["errors"]))
        if captcha_handoff_line:
            out.append(captcha_handoff_line)
        new_diags = sess.consume_unreported_diagnostics()
        if new_diags:
            diag_preview = "; ".join(f"[{d['kind']}] {d['message']}" for d in new_diags[:3])
            if len(new_diags) > 3:
                diag_preview += f" (+{len(new_diags) - 3} more)"
            out.append(f"! page_errors({len(new_diags)}): {diag_preview}")
        cur_url_low = str(sess.last_url or "").lower()
        is_dev_url = any(
            tok in cur_url_low
            for tok in ("://localhost", "://127.0.0.1", "://[::1]", ".local/", ".local:", ".localhost", "file://")
        )
        if sess._custom_viewport or viewport_changed_in_batch or is_dev_url:
            layout_issues = [str(x) for x in (res.get("layoutIssues") or []) if x]
            if layout_issues:
                sig = f"{sess.last_vw}x{sess.last_vh}|" + "|".join(layout_issues)
                if viewport_changed_in_batch or navigated_in_batch or sig != sess._last_layout_sig:
                    sess._last_layout_sig = sig
                    l_prev = "; ".join(layout_issues[:3])
                    if len(layout_issues) > 3:
                        l_prev += f" (+{len(layout_issues) - 3} more)"
                    out.append(f"! layout_issues({len(layout_issues)}): {l_prev}")
            else:
                sess._last_layout_sig = ""
        if navigated_in_batch:
            sess._last_eval_outputs.clear()
        any_eval_truncated = False
        if res.get("evalOutputs"):
            eval_steps_meta = [
                s
                for s in active_steps
                if isinstance(s, dict) and str(s.get("op") or s.get("action") or "").lower() in ("eval", "evaluate")
            ]
            allow_eval_diff = req.get("diff") is not False
            for idx_ev, ev in enumerate(res["evalOutputs"]):
                ev_step = eval_steps_meta[idx_ev] if idx_ev < len(eval_steps_meta) else None
                ov = int(ev_step["maxChars"]) if ev_step and ev_step.get("maxChars") is not None else None
                fmt_ev, was_trunc = _format_eval_output_with_flag(ev, max_chars_override=ov)
                if was_trunc:
                    any_eval_truncated = True
                emitted_ev = fmt_ev
                if (
                    allow_eval_diff
                    and ev_step is not None
                    and ev_step.get("diff") is not False
                    and len(fmt_ev) >= 1500
                ):
                    ev_code = str(
                        ev_step.get("code")
                        or ev_step.get("js")
                        or ev_step.get("script")
                        or ev_step.get("expression")
                        or ev_step.get("expr")
                        or ""
                    ).strip()
                    if ev_code:
                        prev_ev = sess._last_eval_outputs.get(ev_code)
                        if prev_ev == fmt_ev:
                            emitted_ev = f"= unchanged eval ({len(fmt_ev)} chars; pass diff=False for full output)"
                        elif prev_ev and len(prev_ev) >= 1500 and fmt_ev.startswith(prev_ev):
                            delta = fmt_ev[len(prev_ev) :]
                            emitted_ev = f"... [+{len(delta)} chars appended; {len(fmt_ev)} total] ...\n{delta}"
                        sess._last_eval_outputs[ev_code] = fmt_ev
                        if len(sess._last_eval_outputs) > 8:
                            oldest_k = next(iter(sess._last_eval_outputs))
                            if oldest_k != ev_code:
                                sess._last_eval_outputs.pop(oldest_k, None)
                out.append(f"> {emitted_ev}")
        res_lines = res.get("lines") or []
        if req.get("bounds"):
            res_lines = _append_uid_boxes(sess, res_lines)
        out.extend(res_lines)
        if receipt:
            out.insert(0, receipt)
        if not res.get("errors") and not captcha_handoff_line:
            if req.get("observe") == "none":
                quiet_line = f'# ok tab={sess.tab_id} url={json.dumps(str(sess.last_url or ""))}'
                out = [quiet_line] + ([receipt] if receipt else [])
            elif req.get("observe") == "verify" and receipt:
                out = [receipt]
            elif req.get("observe") == "header":
                out = [header.splitlines()[0]] + ([receipt] if receipt else [])
            elif req.get("observe") == "article":
                from fmu.site_extract import extract_article_markdown

                art_raw = evaluate_page(sess._raw_page, "() => window.__fmu.collectArticleSnapshot()")
                art = extract_article_markdown(
                    str((art_raw or {}).get("html") or ""),
                    base_url=str((art_raw or {}).get("url") or sess.last_url or ""),
                )
                art_lines = [header.splitlines()[0]]
                if art.get("title"):
                    art_lines.append(f"# {art['title']}")
                if art.get("byline"):
                    art_lines.append(f"_By {art['byline']}_")
                art_lines.append(art["markdown"])
                out = art_lines
        final_out = "\n".join(out)

        if res.get("unchanged") or any(isinstance(line, str) and line.startswith("= unchanged") for line in res_lines):
            mode_out = "unchanged"
        elif res.get("useDiff"):
            mode_out = "diff"
        else:
            mode_out = "snapshot"

        bridge_kind = "mv3" if sess.is_extension else ("cdp" if self._is_cdp_chrome else "playwright")
        bridge_overhead_ms = max(0.0, in_page_wall_ms - in_page_total_js_ms - nav_wait_ms)
        errs_list = res.get("errors") or []
        perf_payload: dict[str, Any] = {
            "surface": "web",
            "bridge": bridge_kind,
            "replan_aborts": 0, "expect_verified": verified,
            "agent": agent_id,
            "session": sess.tab_id,
            "target": sanitize_url_target(sess.last_url),
            "ops": [
                str(s.get("op") or s.get("action") or "").lower()
                for s in active_steps
                if (s.get("op") or s.get("action"))
            ],
            "step_count": len(active_steps),
            "els": int(res.get("count") or 0),
            "mode_out": mode_out,
            "out_chars": len(final_out),
            "est_tokens": max(1, (len(final_out) + 3) // 4),
            "escalations": all_escalations,
            "error_count": len(errs_list),
            "errors": [sanitize_error(e) for e in errs_list[:3]],
            "timings_ms": {
                "total": round(elapsed_ms, 2),
                "tab_attach": round(tab_attach_ms, 2),
                "bridge_overhead": round(bridge_overhead_ms, 2),
                "nav_wait": round(nav_wait_ms, 2),
                "in_page_exec": round(in_page_exec_ms, 2),
                "in_page_settle": round(in_page_settle_ms, 2),
                "in_page_snap": round(in_page_snap_ms, 2),
                "escalation": round(escalation_ms, 2),
                "ocr": round(ocr_ms, 2),
                "fixed_wait": round(fixed_wait_ms, 2),
            },
        }
        if any_eval_truncated:
            perf_payload["truncated_eval"] = True
        record_perf_event(perf_payload)
        if failed:
            raise _BatchHalt(final_out)
        is_headless_tab = not sess.is_extension and not self._is_cdp_chrome
        preview_file: str | None = sess.last_preview_path
        if _preview_enabled() and sess in self._tabs.values():
            if sess.is_extension and isinstance(res.get("preview"), dict):
                preview_file = self._apply_inline_preview(
                    sess, res["preview"], url_hint=sess.last_url, push_frame=False
                )

        final_op = (
            str(cur_info.get("op") or "")
            or (
                str((active_steps[-1].get("op") or active_steps[-1].get("action") or "")).strip().lower()
                if active_steps and isinstance(active_steps[-1], dict)
                else mb_op
            )
        )
        vw = int(res.get("vw") or sess.last_vw or 1280)
        vh = int(res.get("vh") or sess.last_vh or 800)
        sess.last_vw = vw
        sess.last_vh = vh

        target_short = _short_menubar_target(sess.last_url)
        agent_title = self.group_title(agent_id)
        done_payload.update(
            {
                "surface": "web",
                "target": target_short,
                "op": final_op,
                "agent": agent_title,
                "step_count": len(active_steps),
                "cursor_x": int(cur_info["x"]) if cur_info and cur_info.get("x") is not None else None,
                "cursor_y": int(cur_info["y"]) if cur_info and cur_info.get("y") is not None else None,
                "cursor_label": str(cur_info.get("label") or cur_info.get("uid") or "") if cur_info else None,
                "win_w": vw,
                "win_h": vh,
                "preview_path": preview_file,
                "is_headless": is_headless_tab,
            }
        )
        if (_preview_enabled() and not sess.is_extension and sess in self._tabs.values()
                and not guard_options.get("skipPreview")):
            self._schedule_async_preview(
                sess,
                target=target_short,
                op=final_op,
                agent=agent_title,
                cur_info=cur_info,
                is_headless=is_headless_tab,
            )
        return final_out

    def reset(self, agent: str | None = None) -> None:
        self._run_sync(lambda: self._reset_inner(agent))

    def _reset_inner(self, agent: str | None = None) -> None:
        self._cancel_pending_preview()
        if agent and agent not in ("default", "all"):
            client, sub = self.clients.lookup(agent)
            if client is not None and not sub:
                self.close_agent_tabs(agent)
                for tid in [k for k in self._tabs if self.in_scope(k, agent)]:
                    self._tabs.pop(tid, None)
                    self._tab_last_urls.pop(tid, None)
                    self._tab_last_titles.pop(tid, None)
            prefix = f"{agent}:"
            for tid in [k for k in self._tabs if k.startswith(prefix) or k == agent]:
                self._close_tab_inner(tid)
            for sess in list(self._tabs.values()):
                try:
                    evaluate_page(
                        sess._raw_page,
                        "aid => window.__fmu && window.__fmu.resetAgent && window.__fmu.resetAgent(aid)",
                        agent,
                    )
                    sess._documented_agents.discard(agent)
                except _BROWSER_OPS_ERRORS:
                    pass
            self.cursors.pop(agent, None)
            return
        for sess in list(self._tabs.values()):
            try:
                sess._raw_page.close()
            except _BROWSER_OPS_ERRORS:
                pass
        self._tabs.clear()
        self._sync_headless_empty_state()
        if self._context is not None and not self._is_cdp_chrome:
            try:
                self._context.clear_cookies()
            except _BROWSER_OPS_ERRORS:
                pass
        self._tab_last_urls.clear()
        self._tab_last_titles.clear()
        self._last_tab_steps.clear()
        self.cursors.clear()
        self._next_tab_num = 1

    def _shutdown_bridge(self) -> None:
        with self._bridge_lock:
            if self._ext_bridge_inst is not None:
                self._ext_bridge_inst.shutdown()
                self._ext_bridge_inst = None

    def shutdown(self, timeout_s: float = 5.0) -> None:
        on_worker = threading.get_ident() == self._worker_tid
        ev: threading.Event | None = None
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
            if not on_worker and self._worker.is_alive():
                ev = threading.Event()
                self._cmd_q.put((partial(copy_context().run, self._shutdown_inner), ev, []))
        if on_worker:
            self._shutdown_inner()
            return
        if ev is not None:
            finished = ev.wait(timeout=max(0.1, float(timeout_s)))
            if not finished:
                self._cancel_pending_preview()
                self._force_kill_pw_tree(grace_s=0.5)
                ev.wait(timeout=1.0)
                self._shutdown_bridge()
                flush_telemetry()
            self._cmd_q.put(None)
            self._worker.join(timeout=1.0)
            return
        self._cancel_pending_preview()
        self._force_kill_pw_tree(grace_s=0.5)
        self._shutdown_bridge()
        flush_telemetry()

    def _shutdown_inner(self) -> None:
        self._cancel_pending_preview()
        if self._is_cdp_chrome:
            for sess in list(self._tabs.values()):
                if not sess.is_extension:
                    try:
                        sess._raw_page.close()
                    except _BROWSER_OPS_ERRORS:
                        pass
        self._tabs.clear()
        self._evict_dead_browser()
        self._shutdown_bridge()
        flush_telemetry()


