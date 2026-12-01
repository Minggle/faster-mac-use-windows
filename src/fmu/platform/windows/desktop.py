# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows DesktopBackend implementation backed by COM MTA UIA + PrintWindow + WinRT OCR."""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from fmu import stop_control
from fmu.platform.base import UnsupportedBackgroundControlError
from fmu.platform.windows.screenshot import capture_window_png, get_window_bounds
from fmu.platform.windows.uia_backend import (
    NodeRecord,
    UiaBackend,
    VirtualCursorState,
    append_node_boxes,
    clean_text,
    compute_uid_diff,
    crc32_hex,
    is_dedicated_browser_exe,
    normalize_app_step,
    parse_window_selector,
)
from fmu.telemetry import record_perf_event, sanitize_error

_CONTROL_KEYS = (
    "reset",
    "stop",
    "resume",
    "statusBar",
    "getStatus",
    "clickStatusBar",
    "highlightWindow",
    "togglePreview",
    "toggleZoom",
    "menuOutline",
    "dumpUiSnapshots",
    "statusUpdate",
    "getCursors",
)

_OTHER_PAYLOAD_KEYS = (
    "app",
    "window",
    "windowIndex",
    "url",
    "windowUrl",
    "query",
    "steps",
    "imagePath",
    "ocr",
    "showDocs",
    "stop",
    "resume",
    "statusBar",
    "getStatus",
    "clickStatusBar",
    "highlightWindow",
    "togglePreview",
    "toggleZoom",
    "menuOutline",
    "dumpUiSnapshots",
    "statusUpdate",
)

_PREFERRED_CLICK_ROLES = frozenset(
    {
        "button",
        "link",
        "menuitem",
        "tab",
        "checkbox",
        "radiobutton",
        "popupbutton",
        "switch",
        "disclosuretriangle",
        "row",
        "cell",
        "textfield",
        "textarea",
        "searchfield",
        "combobox",
    }
)

_PREFERRED_SET_ROLES = frozenset(
    {
        "textfield",
        "textarea",
        "document",
        "searchfield",
        "combobox",
        "slider",
    }
)


def _has_active_key(req: dict[str, Any], keys: tuple[str, ...]) -> bool:
    return any(req.get(k) is not None and req.get(k) is not False for k in keys)


def _match_node_by_name(
    nodes: list[NodeRecord],
    elements: list[Any],
    raw_name: str,
    *,
    op: str,
    role_filter: str | None = None,
) -> tuple[Any, NodeRecord] | None:
    candidates = [c.strip().lower() for c in raw_name.split("|") if c.strip()]
    if not candidates:
        return None
    if role_filter:
        preferred: frozenset[str] | None = None
    elif op == "set":
        preferred = _PREFERRED_SET_ROLES
    elif op in ("click", "toggle", "select"):
        preferred = _PREFERRED_CLICK_ROLES
    else:
        preferred = None

    limit = min(len(nodes), len(elements))
    for cand in candidates:
        if preferred is not None:
            for idx in range(limit):
                n = nodes[idx]
                if n.role in preferred and n.label.lower() == cand:
                    return elements[idx], n
        for idx in range(limit):
            n = nodes[idx]
            if (role_filter is None or n.role == role_filter) and n.label.lower() == cand:
                return elements[idx], n
        if preferred is not None:
            for idx in range(limit):
                n = nodes[idx]
                if n.role in preferred and cand in n.label.lower():
                    return elements[idx], n
        for idx in range(limit):
            n = nodes[idx]
            if (role_filter is None or n.role == role_filter) and cand in n.label.lower():
                return elements[idx], n
    return None


class WindowsDesktopBackend:
    """Background-first Windows DesktopBackend using UIA COM MTA + PrintWindow + WinRT OCR."""

    def __init__(self, *, in_daemon: bool = False) -> None:
        self._in_daemon = in_daemon
        self.bounds_agents: set[str] = set()
        self._backend = UiaBackend()
        self._exec_lock = threading.RLock()

    def _format_cursors(self) -> str:
        with self._backend.state.lock:
            cursors = sorted(self._backend.state.agent_cursors.values(), key=lambda c: c.agent)
        lines = [f"# ax-cursors count={len(cursors)}"]
        for c in cursors:
            lines.append(
                f'@cursor agent="{c.agent}" surface=app app="{c.app}" '
                f"uid={c.uid} pos=({c.x},{c.y}) op={c.last_op}"
            )
        return "\n".join(lines)

    def _run_image_ocr(self, req: dict[str, Any], image_path: str) -> str:
        t0 = time.perf_counter()
        clip: dict[str, Any] | None = None
        cw = req.get("clipW")
        ch = req.get("clipH")
        if cw is not None and ch is not None:
            try:
                fw = float(cw)
                fh = float(ch)
                if fw > 0 and fh > 0:
                    clip = {
                        "x": float(req.get("clipX") or 0.0),
                        "y": float(req.get("clipY") or 0.0),
                        "w": fw,
                        "h": fh,
                    }
            except (TypeError, ValueError):
                clip = None

        try:
            from fmu.platform.windows.ocr import WindowsOcrBackend

            items = WindowsOcrBackend().recognize_image(image_path, clip=clip)
        except Exception as exc:
            return f"Error: unable to OCR image at {image_path}: {exc}"

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        lines = [f"# image-ocr count={len(items)} ms={elapsed_ms:.1f}"]
        for idx, item in enumerate(items, 1):
            uid = str(item.get("uid") or f"@ocr{idx}")
            label = clean_text(item.get("label", ""))
            x = int(round(float(item.get("x", 0))))
            y = int(round(float(item.get("y", 0))))
            w = max(1, int(round(float(item.get("w", 1)))))
            h = max(1, int(round(float(item.get("h", 1)))))
            lines.append(f'{uid} canvas-text "{label}" ({x},{y}) [{w}x{h}]')
        return "\n".join(lines)

    def _handle_control_request(self, req: dict[str, Any], other_payload: bool) -> str | None:
        if req.get("stop") is True:
            stop_control.engage_user_stop("User stopped fmu")
            return stop_control.get_menubar_status()

        if req.get("resume") is True:
            stop_control.clear_user_stop()
            if not req.get("reset") and not str(req.get("app") or "").strip() and not req.get("imagePath"):
                return stop_control.get_menubar_status()

        if (
            req.get("statusBar") is True
            or req.get("getStatus") is True
            or req.get("clickStatusBar") is True
            or req.get("highlightWindow") is True
            or req.get("togglePreview") is True
            or req.get("toggleZoom") is True
            or req.get("menuOutline") is True
            or "liveView" in req
            or "menuAction" in req
            or req.get("dumpUiSnapshots")
            or req.get("statusUpdate") is not None
        ):
            if not str(req.get("app") or "").strip() and not req.get("imagePath"):
                from fmu.platform.windows.status import WindowsStatusNotifier
                return WindowsStatusNotifier().status_action(req)

        has_get_cursors = bool(req.get("getCursors"))
        has_reset = req.get("reset") is not None and req.get("reset") is not False

        if has_get_cursors and not other_payload and not has_reset:
            return self._format_cursors()

        if has_reset and not other_payload and not has_get_cursors:
            explicit_agent = req.get("agent") or req.get("cursor")
            agent_str = str(explicit_agent).strip() if explicit_agent is not None else ""
            if agent_str and agent_str not in ("default", "all"):
                self._backend.state.reset(agent=agent_str)
                return f"# fmu-win state reset agent={agent_str}"
            self._backend.state.reset()
            return "# fmu-win state reset"

        if has_reset and other_payload:
            explicit_agent = req.get("agent") or req.get("cursor")
            agent_str = str(explicit_agent).strip() if explicit_agent is not None else ""
            self._backend.state.reset(agent=agent_str or None)

        return None

    def execute(self, req: dict[str, Any]) -> str:
        if req.get("agent") in self.bounds_agents:
            req = {**req, "bounds": True}
        t0 = time.perf_counter()

        is_control = "liveView" in req or "menuAction" in req or _has_active_key(req, _CONTROL_KEYS)
        other_payload = (
            "liveView" in req
            or "menuAction" in req
            or _has_active_key(req, _OTHER_PAYLOAD_KEYS)
        )

        if not is_control and stop_control.is_user_stopped():
            return stop_control.USER_STOPPED_ERROR

        ctrl_out = self._handle_control_request(req, other_payload)
        if ctrl_out is not None:
            return ctrl_out

        if stop_control.is_user_stopped():
            return stop_control.USER_STOPPED_ERROR

        if "steps" in req and req["steps"] is not None:
            if not isinstance(req["steps"], list):
                return "Error: 'steps' must be a JSON array of step objects"
            norm_steps: list[dict[str, Any]] = []
            for idx, st in enumerate(req["steps"]):
                if not isinstance(st, dict):
                    return f"Error: step {idx + 1} must be a JSON object"
                norm_steps.append(normalize_app_step(st))
            req = {**req, "steps": norm_steps}

        img_path = str(req.get("imagePath") or "").strip()
        if img_path:
            out = self._run_image_ocr(req, img_path)
            self._emit_perf(req, out, t0)
            return out

        app_name = str(req.get("app") or "").strip()
        if not app_name:
            return "Error: missing `app` parameter"

        with self._exec_lock:
            try:
                out = self._execute_app_request(req, app_name, t0)
            except Exception as exc:
                from fmu.platform.windows.status import WindowsStatusNotifier
                WindowsStatusNotifier().notify_status("error", {"target": app_name, "op": str(exc)[:200]})
                raise
        self._emit_perf(req, out, t0)
        return out

    def _execute_app_request(self, req: dict[str, Any], app_name: str, t0: float) -> str:
        eff_idx, eff_win, eff_url = parse_window_selector(
            req.get("window"),
            req.get("windowIndex"),
            req.get("url"),
            req.get("windowUrl"),
        )
        win_cand, err_msg = self._backend.win32.resolve_target_window(
            app_name,
            window_filter=eff_win,
            window_index=eff_idx,
            url_filter=eff_url,
        )
        if err_msg or win_cand is None:
            return err_msg or f"Error: app not found ({app_name})"

        raw_agent = str(req.get("agent") or req.get("cursor") or "default").strip()
        agent_id = raw_agent or "default"
        from fmu.platform.windows.status import WindowsStatusNotifier
        notifier = WindowsStatusNotifier()
        if notifier.available():
            notifier.notify_status("working", {"surface": "app", "target": app_name,
                "targetHwnd": win_cand.hwnd, "targetPid": win_cand.pid, "agent": agent_id,
                "previewPath": "", "previewError": "", "op": "snapshot"})
        query_str = str(req.get("query") or "").strip()
        has_query = bool(query_str)

        skip_web_area = (
            is_dedicated_browser_exe(win_cand.exe_stem, app_name)
            and req.get("fullPage") is not True
            and req.get("includeWebArea") is not True
        )
        win_key = f"{app_name.lower()}:{win_cand.title}{':native' if skip_web_area else ''}"
        baseline_key = f"{agent_id}|{win_key}"
        state = self._backend.state

        with state.lock:
            old_pid = state.app_pid_by_key.get(win_key)
        pid_changed = old_pid is not None and old_pid != win_cand.pid
        if pid_changed and old_pid is not None:
            state.handle_pid_change(win_key, old_pid, win_cand.pid)
        else:
            with state.lock:
                state.app_pid_by_key[win_key] = win_cand.pid

        with state.lock:
            had_baseline = baseline_key in state.window_baselines

        steps: list[dict[str, Any]] = req.get("steps") or []
        has_steps = bool(steps)

        current_nodes, current_elements = self._backend.refresh_dirty_or_walk(
            win_cand.hwnd,
            win_key,
            win_cand.pid,
            query=query_str if has_query else None,
            skip_web_area=skip_web_area,
            force_walk=bool(pid_changed or has_query or (not has_steps and req.get("diff") is False)),
        )

        with state.lock:
            if not had_baseline and not has_query and current_nodes:
                state.window_baselines[baseline_key] = list(current_nodes)
                state.window_crc[baseline_key] = crc32_hex(
                    "\n".join(n.compact_line for n in current_nodes)
                )
            prev_nodes = list(state.window_baselines.get(baseline_key, ()))
            prev_crc = state.window_crc.get(baseline_key, "")

        step_errors: list[str] = []
        ocr_output: list[str] = []
        did_mutate = False

        for idx, step in enumerate(steps):
            if stop_control.is_user_stopped():
                return stop_control.USER_STOPPED_ERROR
            op = str(step.get("_eff_op") or "").strip().lower()
            if notifier.available():
                notifier.notify_status("working", {"op": op, "stepCount": idx + 1})
            is_optional = bool(step.get("optional"))
            if not op:
                step_errors.append(
                    f"step {idx + 1}: missing 'op' (or 'action') field in step; supported ops: "
                    "click, set, select, toggle, expand, collapse, move, scroll, type, key, menu, wait, settle, ocr, screenshot"
                )
                continue

            if op == "upload":
                step_errors.append(
                    f'step {idx + 1}: op \'upload\' is only supported on surface="web" '
                    "via the MV3 extension CDP bridge (DOM.setFileInputFiles)"
                )
                continue

            if op not in ("move", "ocr", "screenshot", "snapshot", "diff"):
                did_mutate = True

            if op in ("snapshot", "diff"):
                continue

            if op == "wait":
                ms_val = step.get("ms")
                ms_int = int(round(float(ms_val))) if ms_val is not None else 30
                if not stop_control.interruptible_sleep(max(0, ms_int) / 1000.0):
                    return stop_control.USER_STOPPED_ERROR
                continue

            if op == "settle":
                if not stop_control.interruptible_sleep(0.01):
                    return stop_control.USER_STOPPED_ERROR
                continue

            if op == "ocr":
                try:
                    ocr_output.extend(
                        self._backend.perform_window_ocr(
                            win_cand.hwnd,
                            win_cand.pid,
                            win_key,
                            current_nodes,
                        )
                    )
                except Exception as exc:
                    if not is_optional:
                        step_errors.append(f"step {idx + 1} (ocr): {exc}")
                continue

            if op == "screenshot":
                if did_mutate:
                    if not stop_control.interruptible_sleep(0.025):
                        return stop_control.USER_STOPPED_ERROR
                raw_shot = step.get("value") or step.get("path") or step.get("file") or step.get("target")
                if raw_shot is None and isinstance(step.get("files"), list) and step["files"]:
                    raw_shot = step["files"][0]
                try:
                    saved_path, sw, sh = capture_window_png(
                        win_cand.hwnd,
                        str(raw_shot) if raw_shot is not None else None,
                        pid=win_cand.pid,
                    )
                    ocr_output.append(f'# screenshot path="{saved_path}" size={sw}x{sh}')
                except Exception as exc:
                    if not is_optional:
                        step_errors.append(f"step {idx + 1} (screenshot): {exc}")
                continue

            if op == "drag":
                if not is_optional:
                    raise UnsupportedBackgroundControlError(
                        "Background drag/swipe is not supported on Windows without moving the physical cursor."
                    )
                continue

            if op == "scroll":
                sx = int(step["x"]) if step.get("x") is not None else None
                sy = int(step["y"]) if step.get("y") is not None else None
                dx = int(step.get("dx") or 0)
                dy = int(step["dy"]) if step.get("dy") is not None else -320
                try:
                    self._backend.perform_scroll(
                        top_hwnd=win_cand.hwnd,
                        nodes=current_nodes,
                        elements=current_elements,
                        dx=dx,
                        dy=dy,
                        x=sx,
                        y=sy,
                    )
                except UnsupportedBackgroundControlError:
                    if not is_optional:
                        raise
                except Exception as exc:
                    if not is_optional:
                        step_errors.append(f"step {idx + 1}: {exc}")
                continue

            if op == "key":
                chord = step.get("_eff_key")
                if not chord:
                    if not is_optional:
                        step_errors.append(
                            f"step {idx + 1}: key op requires 'key' (or 'name'/'value') parameter"
                        )
                    continue
                try:
                    self._backend.perform_key(
                        chord,
                        top_hwnd=win_cand.hwnd,
                        pid=win_cand.pid,
                        win_key=win_key,
                        nodes=current_nodes,
                        elements=current_elements,
                        skip_web_area=skip_web_area,
                    )
                except UnsupportedBackgroundControlError:
                    if not is_optional:
                        raise
                except Exception as exc:
                    if not is_optional:
                        step_errors.append(f"step {idx + 1}: {exc}")
                continue

            if op == "type":
                text_val = step.get("_eff_value") or step.get("_eff_name")
                if text_val is None:
                    if not is_optional:
                        step_errors.append(
                            f"step {idx + 1}: type op requires 'value' (or 'text'/'name') parameter"
                        )
                    continue
                with state.lock:
                    cur = state.agent_cursors.get(agent_id)
                    foc_el = state.uid_to_element.get(cur.uid) if (cur and cur.window == win_cand.title) else None
                    foc_rec = state.uid_to_record.get(cur.uid) if (cur and cur.window == win_cand.title) else None
                if foc_el is not None:
                    try:
                        self._backend.perform_element_action(
                            "set",
                            foc_el,
                            foc_rec,
                            top_hwnd=win_cand.hwnd,
                            pid=win_cand.pid,
                            win_key=win_key,
                            value=str(text_val),
                            skip_web_area=skip_web_area,
                        )
                        continue
                    except UnsupportedBackgroundControlError:
                        if not is_optional:
                            raise
                if not is_optional:
                    raise UnsupportedBackgroundControlError(
                        "op='type' without a ValuePattern-capable target cursor cannot inject global keys in background; "
                        "use op='set' on a target uid/name instead."
                    )
                continue

            if op == "menu":
                menu_path = step.get("_eff_menu_path")
                if not menu_path:
                    if not is_optional:
                        step_errors.append(f"step {idx + 1}: menu op requires non-empty 'path' array")
                    continue
                try:
                    self._backend.perform_menu(
                        list(menu_path),
                        top_hwnd=win_cand.hwnd,
                        pid=win_cand.pid,
                        win_key=win_key,
                        nodes=current_nodes,
                        elements=current_elements,
                    )
                except UnsupportedBackgroundControlError:
                    if not is_optional:
                        raise
                except Exception as exc:
                    if not is_optional:
                        step_errors.append(f"step {idx + 1}: {exc}")
                continue

            if op in ("click", "set", "move", "select", "toggle", "expand", "collapse"):
                if op == "set" and step.get("_eff_value") is None:
                    if not is_optional:
                        step_errors.append(
                            f"step {idx + 1}: set op requires 'value' (or 'text') parameter"
                        )
                    continue

                if step.get("x") is not None and step.get("y") is not None and op in ("click", "move"):
                    cx = int(round(float(step["x"])))
                    cy = int(round(float(step["y"])))
                    hit_node = next(
                        (
                            n
                            for n in current_nodes
                            if n.w > 0 and n.h > 0 and n.x <= cx <= (n.x + n.w) and n.y <= cy <= (n.y + n.h)
                        ),
                        None,
                    )
                    with state.lock:
                        state.agent_cursors[agent_id] = VirtualCursorState(
                            agent=agent_id,
                            app=app_name,
                            window=win_cand.title,
                            uid=hit_node.uid if hit_node else "@xy",
                            label=hit_node.label if hit_node else "",
                            x=cx,
                            y=cy,
                            last_op=op,
                        )
                    if op == "move":
                        continue
                    try:
                        self._backend.click_at_occluded_point(
                            cx,
                            cy,
                            top_hwnd=win_cand.hwnd,
                            pid=win_cand.pid,
                            win_key=win_key,
                            nodes=current_nodes,
                            elements=current_elements,
                            skip_web_area=skip_web_area,
                        )
                    except UnsupportedBackgroundControlError:
                        if not is_optional:
                            raise
                    except Exception as exc:
                        if not is_optional:
                            step_errors.append(f"step {idx + 1}: {exc}")
                    continue

                target_el: Any = None
                target_rec: NodeRecord | None = None
                eff_uid = step.get("_eff_uid")
                eff_index = step.get("_eff_index")
                eff_name = step.get("_eff_name")
                role_filter = str(step["role"]).strip().lower() if step.get("role") else None

                if eff_uid is not None and not eff_uid.startswith("@o"):
                    with state.lock:
                        target_el = state.uid_to_element.get(eff_uid)
                        target_rec = state.uid_to_record.get(eff_uid)
                    if target_el is None:
                        current_nodes, current_elements = self._backend.refresh_dirty_or_walk(
                            win_cand.hwnd,
                            win_key,
                            win_cand.pid,
                            query=query_str if has_query else None,
                            skip_web_area=skip_web_area,
                            force_walk=True,
                        )
                        with state.lock:
                            target_el = state.uid_to_element.get(eff_uid)
                            target_rec = state.uid_to_record.get(eff_uid)
                elif eff_index is not None and eff_index >= 1:
                    if eff_index > len(current_elements):
                        current_nodes, current_elements = self._backend.refresh_dirty_or_walk(
                            win_cand.hwnd,
                            win_key,
                            win_cand.pid,
                            query=query_str if has_query else None,
                            skip_web_area=skip_web_area,
                            force_walk=True,
                        )
                    if eff_index <= len(current_elements) and eff_index <= len(current_nodes):
                        target_el = current_elements[eff_index - 1]
                        target_rec = current_nodes[eff_index - 1]
                elif eff_name is not None:
                    matched = _match_node_by_name(
                        current_nodes,
                        current_elements,
                        eff_name,
                        op=op,
                        role_filter=role_filter,
                    )
                    if matched is None:
                        current_nodes, current_elements = self._backend.refresh_dirty_or_walk(
                            win_cand.hwnd,
                            win_key,
                            win_cand.pid,
                            query=query_str if has_query else None,
                            skip_web_area=skip_web_area,
                            force_walk=True,
                        )
                        matched = _match_node_by_name(
                            current_nodes,
                            current_elements,
                            eff_name,
                            op=op,
                            role_filter=role_filter,
                        )
                    if matched is not None:
                        target_el, target_rec = matched

                if target_el is None and op in ("click", "move", "set"):
                    ocr_rec = self._match_ocr_record(win_key, eff_uid, eff_name)
                    if ocr_rec is None and (not current_nodes or (eff_uid is not None and eff_uid.startswith("@o"))):
                        try:
                            self._backend.perform_window_ocr(
                                win_cand.hwnd,
                                win_cand.pid,
                                win_key,
                                current_nodes,
                            )
                            ocr_rec = self._match_ocr_record(win_key, eff_uid, eff_name)
                        except Exception:
                            ocr_rec = None

                    if ocr_rec is not None:
                        vx = ocr_rec.x + ocr_rec.w // 2
                        vy = ocr_rec.y + ocr_rec.h // 2
                        with state.lock:
                            state.agent_cursors[agent_id] = VirtualCursorState(
                                agent=agent_id,
                                app=app_name,
                                window=win_cand.title,
                                uid=ocr_rec.uid,
                                label=ocr_rec.label,
                                x=vx,
                                y=vy,
                                last_op=op,
                            )
                        if op == "move":
                            continue
                        if op == "click":
                            try:
                                self._backend.click_at_occluded_point(
                                    vx,
                                    vy,
                                    top_hwnd=win_cand.hwnd,
                                    pid=win_cand.pid,
                                    win_key=win_key,
                                    nodes=current_nodes,
                                    elements=current_elements,
                                    skip_web_area=skip_web_area,
                                )
                            except UnsupportedBackgroundControlError:
                                if not is_optional:
                                    raise
                            except Exception as exc:
                                if not is_optional:
                                    step_errors.append(f"step {idx + 1}: {exc}")
                            continue
                        if op == "set":
                            child_hwnd = self._backend.win32.find_child_hwnd_at_point(win_cand.hwnd, vx, vy)
                            if child_hwnd and self._backend.win32.win32_control_set_text(
                                child_hwnd,
                                win_cand.hwnd,
                                str(step.get("_eff_value") or ""),
                            ):
                                continue
                            if not is_optional:
                                raise UnsupportedBackgroundControlError(
                                    f"OCR target '{ocr_rec.label}' ({ocr_rec.uid}) at ({vx},{vy}) "
                                    "does not support background text entry."
                                )
                            continue

                if target_el is None:
                    if not is_optional:
                        req_tgt = eff_uid or eff_name or (str(eff_index) if eff_index is not None else "")
                        if not req_tgt:
                            step_errors.append(
                                f"step {idx + 1} ({op}): missing target (uid, name, or target)"
                            )
                        elif skip_web_area and win_key in state.pruned_web_area_windows:
                            step_errors.append(
                                f"step {idx + 1}: target not found ({req_tgt}) — WebArea is pruned on browser apps; "
                                'use surface="web" / cua.listTabs() for page DOM or pass fullPage=true'
                            )
                        else:
                            step_errors.append(f"step {idx + 1}: target not found ({req_tgt})")
                    continue

                if target_rec is not None:
                    vx = target_rec.x + (target_rec.w // 2 if target_rec.w > 0 else 0)
                    vy = target_rec.y + (target_rec.h // 2 if target_rec.h > 0 else 0)
                    with state.lock:
                        state.agent_cursors[agent_id] = VirtualCursorState(
                            agent=agent_id,
                            app=app_name,
                            window=win_cand.title,
                            uid=target_rec.uid,
                            label=target_rec.label,
                            x=vx,
                            y=vy,
                            last_op=op,
                        )

                if op == "move":
                    continue

                try:
                    self._backend.perform_element_action(
                        op,
                        target_el,
                        target_rec,
                        top_hwnd=win_cand.hwnd,
                        pid=win_cand.pid,
                        win_key=win_key,
                        value=step.get("_eff_value"),
                        skip_web_area=skip_web_area,
                    )
                except UnsupportedBackgroundControlError:
                    if not is_optional:
                        raise
                except Exception as exc:
                    if not is_optional:
                        step_errors.append(f"step {idx + 1}: {exc}")
                continue

            if not is_optional:
                step_errors.append(
                    f"step {idx + 1}: unsupported op '{op}'; supported ops: "
                    "click, set, select, toggle, expand, collapse, move, scroll, type, key, menu, wait, settle, ocr, screenshot"
                )

        if stop_control.is_user_stopped():
            return stop_control.USER_STOPPED_ERROR

        if did_mutate:
            if req.get("settle") is not False:
                if not stop_control.interruptible_sleep(0.015):
                    return stop_control.USER_STOPPED_ERROR
            current_nodes, current_elements = self._backend.refresh_dirty_or_walk(
                win_cand.hwnd,
                win_key,
                win_cand.pid,
                query=query_str if has_query else None,
                skip_web_area=skip_web_area,
                force_walk=True,
            )

        new_crc = crc32_hex("\n".join(n.compact_line for n in current_nodes))

        if req.get("ocr") is True or (not current_nodes and not ocr_output and not has_query and not win_cand.is_iconic):
            try:
                ocr_output.extend(
                    self._backend.perform_window_ocr(
                        win_cand.hwnd,
                        win_cand.pid,
                        win_key,
                        current_nodes,
                    )
                )
            except Exception as exc:
                step_errors.append(f"ocr: {exc}")

        with state.lock:
            if not has_query and current_nodes:
                state.window_baselines[baseline_key] = list(current_nodes)
                state.window_crc[baseline_key] = new_crc
            cur_state = state.agent_cursors.get(agent_id)
            doc_key = f"{agent_id}|{app_name}"
            is_first_doc = doc_key not in state.documented_apps
            state.documented_apps.add(doc_key)
            obs_seq = state.pid_mutation_seq.get(win_cand.pid, 0)
            pruned_here = skip_web_area and (win_key in state.pruned_web_area_windows)

        has_move_step = any(s.get("_eff_op") == "move" for s in steps)
        has_snapshot_step = any(s.get("_eff_op") == "snapshot" for s in steps)
        has_diff_step = any(s.get("_eff_op") == "diff" for s in steps)
        explicit_diff: bool | None = req.get("diff")
        if explicit_diff is None:
            if has_diff_step:
                explicit_diff = True
            elif has_snapshot_step and not did_mutate:
                explicit_diff = False
        use_diff = (not has_query) and (
            explicit_diff if explicit_diff is not None else ((did_mutate or has_move_step) and had_baseline)
        )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        header = f'# app="{app_name}" pid={win_cand.pid} win="{win_cand.title}"'
        if agent_id != "default":
            header += f' agent="{agent_id}"'
        if (agent_id != "default" or has_move_step) and cur_state is not None:
            header += f" cursor={cur_state.uid}@({cur_state.x},{cur_state.y})"
        header += f" els={len(current_nodes)} crc={new_crc} obs={obs_seq} ms={elapsed_ms:.1f}"

        if req.get("bounds") is True:
            try:
                bx, by, bw, bh = get_window_bounds(win_cand.hwnd)
            except Exception:
                bx, by, bw, bh = win_cand.x, win_cand.y, win_cand.w, win_cand.h
            header += f" frame={bx},{by},{bw},{bh}"

        if is_first_doc or req.get("showDocs") is True:
            header += (
                "\n# api: click(uid|name), set(uid|name,value), move(uid|name), "
                "type(value), key(chord), menu([path]), ocr(), screenshot(path?)"
            )

        out_lines: list[str] = [header]
        if pruned_here:
            out_lines.append(
                '# web_area: pruned (use surface="web" / cua.listTabs() for page DOM, or pass fullPage=true to include WebArea)'
            )
        if step_errors:
            out_lines.append(f"! errors: {'; '.join(step_errors)}")
        if ocr_output:
            out_lines.extend(ocr_output)

        node_lines: list[str]
        if use_diff and prev_nodes:
            if prev_crc == new_crc:
                node_lines = [f"= unchanged (crc={new_crc})"]
            else:
                delta = compute_uid_diff(prev_nodes, current_nodes)
                node_lines = delta if delta else [f"= unchanged (crc={new_crc})"]
        else:
            node_lines = [n.compact_line for n in current_nodes]

        if req.get("bounds") is True:
            node_lines = append_node_boxes(node_lines, current_nodes + prev_nodes)

        out_lines.extend(node_lines)
        if notifier.available():
            try:
                bx, by, bw, bh = get_window_bounds(win_cand.hwnd)
            except OSError:
                bx, by, bw, bh = win_cand.x, win_cand.y, win_cand.w, win_cand.h
            detail: dict[str, Any] = {"surface": "app", "target": app_name, "agent": agent_id,
                "targetHwnd": win_cand.hwnd, "targetPid": win_cand.pid, "winW": bw, "winH": bh,
                "frame": [bx, by, bw, bh], "previewNodes": [
                    {"uid": n.uid, "label": n.label, "x": n.x-bx, "y": n.y-by, "w": n.w, "h": n.h}
                    for n in current_nodes], "op": "done"}
            if cur_state:
                detail.update(cursorX=cur_state.x-bx, cursorY=cur_state.y-by, cursorLabel=cur_state.label)
            from fmu.prefs import load_prefs
            if load_prefs().get("liveView", False):
                try:
                    dest = notifier.preview_image_path().with_name("native-preview.png")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    detail["previewPath"], _, _ = capture_window_png(win_cand.hwnd, str(dest), pid=win_cand.pid)
                except Exception as exc:
                    detail["previewError"] = str(exc)
            notifier.notify_status("error" if step_errors else "idle", detail)
        return "\n".join(out_lines)

    def _match_ocr_record(
        self,
        win_key: str,
        eff_uid: str | None,
        eff_name: str | None,
    ) -> NodeRecord | None:
        with self._backend.state.lock:
            recs = list(self._backend.state.latest_ocr_records.get(win_key, ()))
        if eff_uid is not None and eff_uid.startswith("@o"):
            return next((r for r in recs if r.uid == eff_uid), None)
        if eff_name:
            cands = [c.strip().lower() for c in eff_name.split("|") if c.strip()]
            for cand in cands:
                exact = next((r for r in recs if r.label.lower() == cand), None)
                if exact is not None:
                    return exact
                sub = next((r for r in recs if cand in r.label.lower()), None)
                if sub is not None:
                    return sub
        return None

    def _emit_perf(self, req: dict[str, Any], out: str, t0: float) -> None:
        total_ms = (time.perf_counter() - t0) * 1000.0
        first_line = out.splitlines()[0] if out else ""
        ms_m = re.search(r"\bms=([\d.]+)", first_line)
        els_m = re.search(r"\bels=(\d+)", first_line)
        native_ms = float(ms_m.group(1)) if ms_m else total_ms
        els_count = int(els_m.group(1)) if els_m else 0
        steps_list = req.get("steps") or []
        if "= unchanged" in out:
            mode_out = "unchanged"
        elif req.get("diff") is True or any(
            line.startswith(("+ ", "~ ", "- ")) for line in out.splitlines()[1:6]
        ):
            mode_out = "diff"
        else:
            mode_out = "snapshot"
        errs = [
            sanitize_error(line[len("! errors: ") :] if line.startswith("! errors: ") else line)
            for line in out.splitlines()
            if line.startswith(("! errors:", "Error:"))
        ]
        record_perf_event(
            {
                "surface": "app",
                "bridge": "uia",
                "agent": str(req.get("agent") or "default"),
                "target": str(req.get("app") or ""),
                "ops": [
                    str(st.get("_eff_op") or st.get("op") or st.get("action") or "").lower()
                    for st in steps_list
                    if isinstance(st, dict) and (st.get("_eff_op") or st.get("op") or st.get("action"))
                ],
                "step_count": len(steps_list),
                "els": els_count,
                "mode_out": mode_out,
                "out_chars": len(out),
                "est_tokens": max(1, (len(out) + 3) // 4),
                "cold_start": False,
                "error_count": len(errs),
                "errors": errs[:3],
                "timings_ms": {
                    "total": round(total_ms, 2),
                    "daemon_boot": 0.0,
                    "native_ax": round(native_ms, 2),
                    "ipc_overhead": 0.0,
                },
            },
            sync=not self._in_daemon,
        )

    def reset(self, bounds_agents: set[str] | None = None) -> str:
        if bounds_agents is not None:
            self.bounds_agents = bounds_agents
        self._backend.state.reset()
        return "# fmu-win state reset"

    def shutdown(self, stop_daemon: bool = False) -> None:
        _ = stop_daemon
        self._backend.shutdown()
