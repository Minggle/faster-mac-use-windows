# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows UI Automation (UIA) background engine + safe classic Win32 message whitelist."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
import threading
from typing import Any
from urllib.parse import urlparse
import zlib

from fmu.platform.base import UnsupportedBackgroundControlError
from fmu.platform.windows.com_thread import ComMtaThread
from fmu.platform.windows.screenshot import capture_window_png, get_window_bounds

# UIA ControlType IDs (UIAutomationClient.h)
UIA_ButtonControlTypeId = 50000
UIA_CalendarControlTypeId = 50001
UIA_CheckBoxControlTypeId = 50002
UIA_ComboBoxControlTypeId = 50003
UIA_EditControlTypeId = 50004
UIA_HyperlinkControlTypeId = 50005
UIA_ImageControlTypeId = 50006
UIA_ListItemControlTypeId = 50007
UIA_ListControlTypeId = 50008
UIA_MenuControlTypeId = 50009
UIA_MenuBarControlTypeId = 50010
UIA_MenuItemControlTypeId = 50011
UIA_ProgressBarControlTypeId = 50012
UIA_RadioButtonControlTypeId = 50013
UIA_ScrollBarControlTypeId = 50014
UIA_SliderControlTypeId = 50015
UIA_SpinnerControlTypeId = 50016
UIA_StatusBarControlTypeId = 50017
UIA_TabControlTypeId = 50018
UIA_TabItemControlTypeId = 50019
UIA_TextControlTypeId = 50020
UIA_ToolBarControlTypeId = 50021
UIA_ToolTipControlTypeId = 50022
UIA_TreeControlTypeId = 50023
UIA_TreeItemControlTypeId = 50024
UIA_CustomControlTypeId = 50025
UIA_GroupControlTypeId = 50026
UIA_ThumbControlTypeId = 50027
UIA_DataGridControlTypeId = 50028
UIA_DataItemControlTypeId = 50029
UIA_DocumentControlTypeId = 50030
UIA_SplitButtonControlTypeId = 50031
UIA_WindowControlTypeId = 50032
UIA_PaneControlTypeId = 50033
UIA_HeaderControlTypeId = 50034
UIA_HeaderItemControlTypeId = 50035
UIA_TableControlTypeId = 50036
UIA_TitleBarControlTypeId = 50037
UIA_SeparatorControlTypeId = 50038

_CONTROL_TYPE_TO_ROLE: dict[int, str] = {
    UIA_ButtonControlTypeId: "button",
    UIA_SplitButtonControlTypeId: "button",
    UIA_CalendarControlTypeId: "calendar",
    UIA_CheckBoxControlTypeId: "checkbox",
    UIA_ComboBoxControlTypeId: "combobox",
    UIA_EditControlTypeId: "textfield",
    UIA_HyperlinkControlTypeId: "link",
    UIA_ImageControlTypeId: "image",
    UIA_ListItemControlTypeId: "row",
    UIA_ListControlTypeId: "list",
    UIA_MenuControlTypeId: "menu",
    UIA_MenuBarControlTypeId: "menubar",
    UIA_MenuItemControlTypeId: "menuitem",
    UIA_ProgressBarControlTypeId: "progressbar",
    UIA_RadioButtonControlTypeId: "radiobutton",
    UIA_ScrollBarControlTypeId: "scrollbar",
    UIA_SliderControlTypeId: "slider",
    UIA_SpinnerControlTypeId: "incrementor",
    UIA_StatusBarControlTypeId: "statusbar",
    UIA_TabControlTypeId: "tab",
    UIA_TabItemControlTypeId: "tab",
    UIA_TextControlTypeId: "statictext",
    UIA_ToolBarControlTypeId: "toolbar",
    UIA_ToolTipControlTypeId: "tooltip",
    UIA_TreeControlTypeId: "tree",
    UIA_TreeItemControlTypeId: "row",
    UIA_CustomControlTypeId: "custom",
    UIA_GroupControlTypeId: "group",
    UIA_ThumbControlTypeId: "thumb",
    UIA_DataGridControlTypeId: "table",
    UIA_DataItemControlTypeId: "row",
    UIA_DocumentControlTypeId: "document",
    UIA_WindowControlTypeId: "dialog",
    UIA_PaneControlTypeId: "pane",
    UIA_HeaderControlTypeId: "header",
    UIA_HeaderItemControlTypeId: "headeritem",
    UIA_TableControlTypeId: "table",
    UIA_TitleBarControlTypeId: "titlebar",
    UIA_SeparatorControlTypeId: "separator",
}

INTERACTIVE_ROLES: frozenset[str] = frozenset(
    {
        "button",
        "textfield",
        "textarea",
        "document",
        "searchfield",
        "checkbox",
        "radiobutton",
        "combobox",
        "popupbutton",
        "menuitem",
        "menubar",
        "tab",
        "link",
        "statictext",
        "slider",
        "list",
        "row",
        "cell",
        "incrementor",
        "switch",
        "disclosuretriangle",
        "sheet",
        "dialog",
    }
)

_LEGACY_ACTION_ROLES: frozenset[str] = frozenset(
    {
        "button",
        "checkbox",
        "radiobutton",
        "menuitem",
        "tab",
        "link",
        "row",
        "combobox",
        "incrementor",
        "switch",
        "disclosuretriangle",
    }
)

_LABEL_ASSOC_ROLES: frozenset[str] = frozenset({"textfield", "combobox", "slider", "list"})

_DEDICATED_BROWSER_STEMS: frozenset[str] = frozenset(
    {
        "chrome",
        "msedge",
        "chromium",
        "brave",
        "firefox",
        "chrome-headless-shell",
    }
)

_APP_ALIASES: dict[str, set[str]] = {
    "notepad": {"notepad", "windows notepad"},
    "msedge": {"microsoft edge", "edge", "msedge"},
    "chrome": {"google chrome", "chrome"},
    "chromium": {"chromium", "chrome-headless-shell"},
    "brave": {"brave", "brave browser"},
    "firefox": {"firefox", "mozilla firefox"},
    "explorer": {"file explorer", "windows explorer", "explorer"},
    "calc": {"calculator", "calc", "applicationframehost"},
    "mspaint": {"paint", "mspaint"},
    "cmd": {"command prompt", "cmd"},
    "powershell": {"windows powershell", "powershell"},
    "windowsterminal": {"windows terminal", "terminal", "wt"},
}

# Win32 constants
_DWMWA_CLOAKED = 14
_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_BS_TYPEMASK = 0x0000000F
_BS_OWNERDRAW = 0x0000000B
_BM_GETCHECK = 0x00F0
_BM_SETCHECK = 0x00F1
_WM_SETTEXT = 0x000C
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_WM_COMMAND = 0x0111
_EM_SETSEL = 0x00B1
_EM_REPLACESEL = 0x00C2
_ES_PASSWORD = 0x0020
_WM_VSCROLL = 0x0115
_WM_HSCROLL = 0x0114
_WM_MOUSEWHEEL = 0x020A
_WM_MOUSEHWHEEL = 0x020E
_CB_SETCURSEL = 0x014E
_CB_FINDSTRINGEXACT = 0x0158
_CB_GETCOUNT = 0x0146
_CB_GETLBTEXTLEN = 0x0149
_CB_GETLBTEXT = 0x0148
_CBN_SELCHANGE = 1
_LB_SETCURSEL = 0x0186
_LB_FINDSTRINGEXACT = 0x01A2
_LB_GETCOUNT = 0x018B
_LB_GETTEXTLEN = 0x018A
_LB_GETTEXT = 0x0189
_LBN_SELCHANGE = 1
_SMTO_BLOCK = 0x0001
_SMTO_ABORTIFHUNG = 0x0002
_CWP_SKIPINVISIBLE = 0x0001
_CWP_SKIPDISABLED = 0x0002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_E_ACCESSDENIED_HRESULT = -2147024891  # 0x80070005
_UIA_E_ELEMENTNOTAVAILABLE = -2147220991  # 0x80040201
_RPC_E_SERVER_UNAVAILABLE = -2147023174  # 0x800706BA
_SB_LINEUP = 0
_SB_LINEDOWN = 1
_SB_PAGEUP = 2
_SB_PAGEDOWN = 3

_WIN32_EDIT_CLASSES = frozenset(
    {
        "edit",
        "richedit",
        "richedit20a",
        "richedit20w",
        "richedit50w",
        "richeditd2dpt",
    }
)

_dpi_initialized = False
_dpi_lock = threading.Lock()


@dataclass
class NodeRecord:
    uid: str
    struct_key: str
    role: str
    label: str
    value: str
    enabled: bool
    x: int
    y: int
    w: int
    h: int
    runtime_id: tuple[int, ...] = ()
    child_hwnd: int = 0
    control_type: int = 0
    class_name: str = ""
    automation_id: str = ""

    @property
    def compact_line(self) -> str:
        s = f"{self.uid} {self.role}"
        if self.label:
            s += f' "{self.label}"'
        if self.value and self.value != self.label:
            s += f' val="{self.value}"'
        if not self.enabled:
            s += " [disabled]"
        return s

    @property
    def body_without_uid(self) -> str:
        s = self.role
        if self.label:
            s += f' "{self.label}"'
        if self.value and self.value != self.label:
            s += f' val="{self.value}"'
        if not self.enabled:
            s += " [disabled]"
        return s


@dataclass
class VirtualCursorState:
    agent: str
    app: str
    window: str
    uid: str
    label: str
    x: int
    y: int
    last_op: str


@dataclass
class WindowCandidate:
    hwnd: int
    pid: int
    exe_name: str
    exe_stem: str
    title: str
    x: int
    y: int
    w: int
    h: int
    is_iconic: bool = False


def clean_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    s = str(val)
    return s.replace("\r", " ").replace("\n", " ").strip()


def crc32_hex(text: str) -> str:
    return f"{zlib.crc32(text.encode('utf-8')) & 0xFFFFFFFF:08x}"


def parse_normalized_uid(raw: Any) -> str | None:
    if raw is None:
        return None
    c = str(raw).strip()
    if len(c) < 3:
        return None
    if c.startswith("@ocr"):
        suffix = c[4:]
        if suffix and suffix.isdigit():
            return "@o" + suffix
    if c.startswith("@o"):
        suffix = c[2:]
        if suffix and suffix.isdigit():
            return "@o" + suffix
    if c.startswith(("@a", "@u", "@e")):
        suffix = c[2:]
        if suffix and suffix.isdigit():
            return "@a" + suffix
    return None


def split_menu_path_string(raw: str) -> list[str]:
    trimmed = raw.strip()
    if not trimmed:
        return []
    normalized = trimmed.replace("→", ">").replace("/", ">")
    if ">" in normalized:
        return [part.strip() for part in normalized.split(">") if part.strip()]
    return [trimmed]


def compute_uid_diff(old_nodes: list[NodeRecord], new_nodes: list[NodeRecord]) -> list[str]:
    old_by_uid = {n.uid: n for n in old_nodes}
    new_by_uid = {n.uid: n for n in new_nodes}
    delta: list[str] = []
    for old in old_nodes:
        if old.uid not in new_by_uid:
            delta.append(f"- {old.compact_line}")
    for cur in new_nodes:
        prev = old_by_uid.get(cur.uid)
        if prev is not None:
            if prev.body_without_uid != cur.body_without_uid:
                if prev.role == cur.role and prev.label != cur.label and not cur.value:
                    delta.append(f'~ {cur.uid} {cur.role} "{prev.label}" -> "{cur.label}"')
                elif prev.value != cur.value:
                    delta.append(
                        f'~ {cur.uid} {cur.role} "{cur.label}" val="{prev.value}" -> val="{cur.value}"'
                    )
                else:
                    delta.append(f"~ {cur.compact_line}")
        else:
            delta.append(f"+ {cur.compact_line}")
    return delta


def append_node_boxes(lines: list[str], nodes: list[NodeRecord]) -> list[str]:
    by_uid: dict[str, NodeRecord] = {}
    for node in nodes:
        by_uid.setdefault(node.uid, node)
    out: list[str] = []
    for line in lines:
        body = line
        if body.startswith(("+ ", "~ ", "- ")):
            body = body[2:]
        uid = body.split(" ", 1)[0] if body else ""
        n = by_uid.get(uid)
        if n is not None:
            out.append(f"{line} box={n.x},{n.y},{n.w},{n.h}")
        else:
            out.append(line)
    return out


def map_uia_control_type(control_type_id: int, class_name: str = "") -> str:
    role = _CONTROL_TYPE_TO_ROLE.get(int(control_type_id), "")
    if not role:
        cls_low = class_name.strip().lower()
        if cls_low == "button":
            return "button"
        if cls_low in _WIN32_EDIT_CLASSES:
            return "textfield"
        if cls_low == "combobox":
            return "combobox"
        if cls_low == "listbox":
            return "list"
        if cls_low == "static":
            return "statictext"
        return "custom"
    return role


def is_dedicated_browser_exe(exe_stem: str, app_name: str = "") -> bool:
    stem = exe_stem.strip().lower()
    if stem in _DEDICATED_BROWSER_STEMS:
        return True
    app_low = app_name.strip().lower()
    return app_low in {
        "google chrome",
        "chrome",
        "microsoft edge",
        "edge",
        "msedge",
        "chromium",
        "brave",
        "brave browser",
        "firefox",
        "mozilla firefox",
    }


def extract_url_host(raw: str) -> str | None:
    trimmed = raw.strip().lower()
    if not trimmed:
        return None
    parsed = urlparse(trimmed if "://" in trimmed else (f"https://{trimmed}" if ("/" in trimmed or "." in trimmed) else ""))
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    if "://" not in trimmed and "." not in host:
        return None
    return host[4:] if host.startswith("www.") else host


def parse_window_selector(
    window_val: Any = None,
    window_index: Any = None,
    url_val: Any = None,
    window_url_val: Any = None,
) -> tuple[int | None, str | None, str | None]:
    eff_idx: int | None = None
    if window_index is not None and not isinstance(window_index, bool):
        try:
            eff_idx = int(window_index)
        except (TypeError, ValueError):
            eff_idx = None

    eff_win: str | None = None
    if eff_idx is None and window_val is not None:
        if isinstance(window_val, int) and not isinstance(window_val, bool):
            eff_idx = int(window_val)
        elif isinstance(window_val, str):
            raw = window_val.strip()
            low = raw.lower()
            if low.isdigit():
                eff_idx = int(low)
            elif low.startswith("#") and low[1:].isdigit():
                eff_idx = int(low[1:])
            elif low.startswith("index:") and low[6:].strip().isdigit():
                eff_idx = int(low[6:].strip())
            elif raw:
                eff_win = raw

    eff_url: str | None = None
    for cand in (window_url_val, url_val):
        if cand is not None:
            s = str(cand).strip()
            if s:
                eff_url = s
                break

    return eff_idx, eff_win, eff_url


def describe_available_windows(wins: list[WindowCandidate]) -> str:
    if not wins:
        return "none"
    parts: list[str] = []
    for idx, w in enumerate(wins, 1):
        main_tag = " [main]" if idx == 1 else ""
        parts.append(f'[{idx}] "{w.title}"{main_tag}')
    return ", ".join(parts)


def normalize_app_step(raw_step: dict[str, Any]) -> dict[str, Any]:
    from fmu.browser_engine import normalize_step_dict

    step = normalize_step_dict(raw_step)
    raw_op = str(step.get("op") or step.get("action") or "").strip().lower()
    uid = _step_uid(step)
    name = _step_name(step)
    value = _step_value(step)
    key = _step_key(step)
    index = _step_int(step, "index")

    if raw_op == "press":
        if (
            key is not None
            and step.get("uid") is None
            and step.get("ref") is None
            and step.get("target") is None
            and step.get("label") is None
            and index is None
        ):
            eff_op = "key"
        else:
            eff_op = "click"
    elif raw_op == "type":
        has_explicit_target = (
            any(
                step.get(k) is not None
                for k in ("uid", "ref", "target", "selector", "label", "index")
            )
            or (step.get("name") is not None and value is not None)
            or (uid is not None)
        )
        eff_op = "set" if has_explicit_target else "type"
    elif raw_op == "tap":
        eff_op = "click"
    elif raw_op in ("fill", "input"):
        eff_op = "set"
    elif raw_op in ("hover", "cursor", "point"):
        eff_op = "move"
    elif raw_op in ("sleep", "delay"):
        eff_op = "wait"
    elif raw_op in ("hotkey", "shortcut"):
        eff_op = "key"
    elif raw_op in ("scroll", "wheel"):
        eff_op = "scroll"
    elif raw_op in ("drag", "swipe"):
        eff_op = "drag"
    else:
        eff_op = raw_op

    out = dict(step)
    out["_eff_op"] = eff_op
    out["_eff_uid"] = uid
    out["_eff_name"] = name
    out["_eff_value"] = value
    out["_eff_key"] = key
    out["_eff_index"] = index
    out["_eff_menu_path"] = _step_menu_path(step)
    return out


def _step_str(step: dict[str, Any], k: str) -> str | None:
    v = step.get(k)
    if v is None or isinstance(v, (bool, dict, list)):
        return None
    s = str(v).strip()
    return s if s else None


def _step_int(step: dict[str, Any], k: str) -> int | None:
    v = step.get(k)
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


def _step_uid(step: dict[str, Any]) -> str | None:
    for k in ("uid", "ref", "target", "selector", "name", "label"):
        norm = parse_normalized_uid(step.get(k))
        if norm is not None:
            return norm
    return None


def _step_name(step: dict[str, Any]) -> str | None:
    for k in ("name", "label", "target", "ref", "selector"):
        s = _step_str(step, k)
        if s is not None and parse_normalized_uid(s) is None:
            return s
    return None


def _step_value(step: dict[str, Any]) -> str | None:
    for k in ("value", "text"):
        v = step.get(k)
        if v is not None and not isinstance(v, (dict, list)):
            return str(v)
    return None


def _step_key(step: dict[str, Any]) -> str | None:
    for k in ("key", "name", "value", "text", "target"):
        s = _step_str(step, k)
        if s is not None:
            return s
    return None


def _step_menu_path(step: dict[str, Any]) -> list[str] | None:
    for k in ("path", "menu"):
        v = step.get(k)
        if isinstance(v, list):
            parts = [str(x).strip() for x in v if str(x).strip()]
            return parts
        if isinstance(v, str) and v.strip():
            return split_menu_path_string(v)
    for k in ("target", "name", "label", "value", "text"):
        s = _step_str(step, k)
        if s is not None:
            parts = split_menu_path_string(s)
            if parts:
                return parts
    return None


class Win32Helper:
    """Lazy-loading Win32 helper using ctypes with 64-bit pointer safety and zero foreground calls."""

    def __init__(self) -> None:
        self._apis: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        if self._apis is not None:
            return self._apis
        with self._lock:
            if self._apis is not None:
                return self._apis
            import ctypes
            from ctypes import wintypes

            ULONG_PTR = ctypes.c_size_t
            LONG_PTR = ctypes.c_ssize_t
            DWORD_PTR = ULONG_PTR
            PDWORD_PTR = ctypes.POINTER(DWORD_PTR)
            WPARAM = ULONG_PTR
            LPARAM = LONG_PTR
            LRESULT = LONG_PTR

            user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            try:
                dwmapi: Any = ctypes.WinDLL("dwmapi", use_last_error=False)  # type: ignore[attr-defined]
            except OSError:
                dwmapi = None

            user32.IsWindow.argtypes = [wintypes.HWND]
            user32.IsWindow.restype = wintypes.BOOL
            user32.IsWindowVisible.argtypes = [wintypes.HWND]
            user32.IsWindowVisible.restype = wintypes.BOOL
            user32.IsIconic.argtypes = [wintypes.HWND]
            user32.IsIconic.restype = wintypes.BOOL
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            user32.GetWindowThreadProcessId.restype = wintypes.DWORD
            user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            user32.GetWindowTextLengthW.restype = ctypes.c_int
            user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetWindowTextW.restype = ctypes.c_int
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, LPARAM)
            user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, LPARAM]
            user32.EnumChildWindows.restype = wintypes.BOOL
            user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetClassNameW.restype = ctypes.c_int
            user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            user32.GetWindowRect.restype = wintypes.BOOL
            user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongW.restype = wintypes.LONG
            user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
            user32.GetDlgCtrlID.restype = ctypes.c_int
            user32.GetParent.argtypes = [wintypes.HWND]
            user32.GetParent.restype = wintypes.HWND
            user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
            user32.ScreenToClient.restype = wintypes.BOOL
            user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
            user32.ChildWindowFromPointEx.restype = wintypes.HWND
            user32.SendMessageTimeoutW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                WPARAM,
                LPARAM,
                wintypes.UINT,
                wintypes.UINT,
                PDWORD_PTR,
            ]
            user32.SendMessageTimeoutW.restype = LRESULT
            user32.GetMenu.argtypes = [wintypes.HWND]
            user32.GetMenu.restype = wintypes.HMENU
            user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
            user32.GetSubMenu.restype = wintypes.HMENU
            user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
            user32.GetMenuItemCount.restype = ctypes.c_int
            user32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
            user32.GetMenuItemID.restype = wintypes.UINT
            user32.GetMenuStringW.argtypes = [
                wintypes.HMENU,
                wintypes.UINT,
                wintypes.LPWSTR,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.GetMenuStringW.restype = ctypes.c_int
            try:
                user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
                user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            except AttributeError:
                pass

            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

            if dwmapi is not None:
                dwmapi.DwmGetWindowAttribute.argtypes = [
                    wintypes.HWND,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                ]
                dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

            self._apis = {
                "ctypes": ctypes,
                "wintypes": wintypes,
                "user32": user32,
                "kernel32": kernel32,
                "dwmapi": dwmapi,
                "DWORD_PTR": DWORD_PTR,
                "WPARAM": WPARAM,
                "LPARAM": LPARAM,
                "WNDENUMPROC": WNDENUMPROC,
            }
            return self._apis

    def ensure_dpi_aware(self) -> None:
        global _dpi_initialized
        if _dpi_initialized:
            return
        with _dpi_lock:
            if _dpi_initialized:
                return
            apis = self._load()
            ctypes = apis["ctypes"]
            user32 = apis["user32"]
            try:
                if hasattr(user32, "SetProcessDpiAwarenessContext"):
                    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except Exception:
                pass
            _dpi_initialized = True

    def is_process_alive(self, pid: int) -> bool:
        if pid <= 0:
            return False
        apis = self._load()
        kernel32 = apis["kernel32"]
        wintypes = apis["wintypes"]
        ctypes = apis["ctypes"]
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return int(code.value) == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    def get_process_exe(self, pid: int) -> str:
        if pid <= 0:
            return ""
        apis = self._load()
        kernel32 = apis["kernel32"]
        wintypes = apis["wintypes"]
        ctypes = apis["ctypes"]
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def get_window_text(self, hwnd: int) -> str:
        apis = self._load()
        user32 = apis["user32"]
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        hwnd_ptr = wintypes.HWND(int(hwnd))
        n = int(user32.GetWindowTextLengthW(hwnd_ptr))
        cap = max(256, n + 2)
        buf = ctypes.create_unicode_buffer(cap)
        copied = int(user32.GetWindowTextW(hwnd_ptr, buf, cap))
        return buf.value[:copied] if copied > 0 else ""

    def get_control_text(self, hwnd: int) -> str:
        """Read cross-process child control text reliably via WM_GETTEXTLENGTH/WM_GETTEXT."""
        if not hwnd:
            return ""
        apis = self._load()
        ctypes = apis["ctypes"]
        try:
            length = int(self.send_message_timeout(hwnd, _WM_GETTEXTLENGTH, 0, 0))
        except OSError:
            return self.get_window_text(hwnd)
        if length <= 0:
            return ""
        cap = min(max(length + 2, 256), 1048576)
        buf = ctypes.create_unicode_buffer(cap)
        addr = ctypes.cast(buf, ctypes.c_void_p).value or 0
        try:
            copied = int(self.send_message_timeout(hwnd, _WM_GETTEXT, cap, addr))
        except OSError:
            return self.get_window_text(hwnd)
        return buf.value[:copied] if copied > 0 else ""

    def has_browser_render_child(self, hwnd: int) -> bool:
        """Detect browser renderer child HWNDs even when renderer UIA accessibility is lazy."""
        if not hwnd:
            return False
        apis = self._load()
        user32 = apis["user32"]
        wintypes = apis["wintypes"]
        WNDENUMPROC = apis["WNDENUMPROC"]
        found = False

        @WNDENUMPROC
        def _cb(ch_hwnd: Any, _lparam: int) -> bool:
            nonlocal found
            if ch_hwnd:
                cls_name = self.get_class_name(int(ch_hwnd))
                if cls_name in ("Chrome_RenderWidgetHostHWND", "MozillaContentWindowClass"):
                    found = True
                    return False
            return True

        try:
            user32.EnumChildWindows(wintypes.HWND(int(hwnd)), _cb, 0)
        except Exception:
            return False
        return found

    def get_class_name(self, hwnd: int) -> str:
        apis = self._load()
        user32 = apis["user32"]
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        buf = ctypes.create_unicode_buffer(256)
        copied = int(user32.GetClassNameW(wintypes.HWND(int(hwnd)), buf, 256))
        return buf.value[:copied] if copied > 0 else ""

    def get_window_style(self, hwnd: int) -> int:
        apis = self._load()
        user32 = apis["user32"]
        wintypes = apis["wintypes"]
        return int(user32.GetWindowLongW(wintypes.HWND(int(hwnd)), _GWL_STYLE))

    def is_window_valid(self, hwnd: int) -> bool:
        if not hwnd:
            return False
        apis = self._load()
        return bool(apis["user32"].IsWindow(apis["wintypes"].HWND(int(hwnd))))

    def is_cloaked(self, hwnd: int) -> bool:
        apis = self._load()
        dwmapi = apis["dwmapi"]
        if dwmapi is None:
            return False
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        cloaked = wintypes.DWORD(0)
        hr = int(
            dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(int(hwnd)),
                _DWMWA_CLOAKED,
                ctypes.byref(cloaked),
                ctypes.sizeof(wintypes.DWORD),
            )
        )
        return hr == 0 and int(cloaked.value) != 0

    def enumerate_windows(self) -> list[WindowCandidate]:
        self.ensure_dpi_aware()
        apis = self._load()
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        user32 = apis["user32"]

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, apis["LPARAM"])
        user32.EnumWindows.argtypes = [WNDENUMPROC, apis["LPARAM"]]
        user32.EnumWindows.restype = wintypes.BOOL

        hwnds: list[int] = []

        @WNDENUMPROC
        def _cb(hwnd_val: Any, _lparam: int) -> bool:
            if hwnd_val:
                hwnds.append(int(hwnd_val))
            return True

        user32.EnumWindows(_cb, 0)

        results: list[WindowCandidate] = []
        exe_cache: dict[int, str] = {}
        for hwnd in hwnds:
            hwnd_ptr = wintypes.HWND(hwnd)
            if not user32.IsWindowVisible(hwnd_ptr):
                continue
            if self.is_cloaked(hwnd):
                continue
            ex_style = int(user32.GetWindowLongW(hwnd_ptr, _GWL_EXSTYLE))
            title = clean_text(self.get_window_text(hwnd))
            if (ex_style & _WS_EX_TOOLWINDOW) and not title:
                continue
            is_iconic = bool(user32.IsIconic(hwnd_ptr))
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd_ptr, ctypes.byref(rect))
            w = int(rect.right - rect.left)
            h = int(rect.bottom - rect.top)
            if not is_iconic and (w <= 1 or h <= 1):
                continue

            pid_dw = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd_ptr, ctypes.byref(pid_dw))
            pid = int(pid_dw.value)
            if pid <= 0 or pid == os.getpid():
                continue

            exe_path = exe_cache.get(pid)
            if exe_path is None:
                exe_path = self.get_process_exe(pid)
                exe_cache[pid] = exe_path
            exe_name = Path(exe_path).name if exe_path else ""
            exe_stem = Path(exe_path).stem.lower() if exe_path else ""

            results.append(
                WindowCandidate(
                    hwnd=hwnd,
                    pid=pid,
                    exe_name=exe_name,
                    exe_stem=exe_stem,
                    title=title,
                    x=int(rect.left),
                    y=int(rect.top),
                    w=w,
                    h=h,
                    is_iconic=is_iconic,
                )
            )
        return results

    def find_app_windows(self, app_name: str) -> list[WindowCandidate]:
        all_wins = self.enumerate_windows()
        target = app_name.strip().lower()
        if not target:
            return []

        target_stem = target[:-4] if target.endswith(".exe") else target
        alias_stems: set[str] = {target_stem}
        for stem, aliases in _APP_ALIASES.items():
            if target_stem == stem or target in aliases:
                alias_stems.add(stem)
                alias_stems.update(aliases)

        # Tier 1: Exe stem / alias match (captures multi-process browsers and standard desktop apps)
        exe_matches = [
            w
            for w in all_wins
            if w.exe_stem in alias_stems or w.exe_name.lower() == target
        ]
        if exe_matches:
            matched_pids = {w.pid for w in exe_matches}
            return [w for w in all_wins if w.pid in matched_pids or w.exe_stem in alias_stems]

        # Tier 2: Exact window title match -> all windows of matched PID(s)
        exact_title = [w for w in all_wins if w.title.lower() == target]
        if exact_title:
            matched_pids = {w.pid for w in exact_title}
            return [w for w in all_wins if w.pid in matched_pids]

        # Tier 3: Substring window title match -> all windows of matched PID(s)
        sub_title = [w for w in all_wins if target in w.title.lower()]
        if sub_title:
            matched_pids = {w.pid for w in sub_title}
            return [w for w in all_wins if w.pid in matched_pids]

        return []

    def resolve_target_window(
        self,
        app_name: str,
        window_filter: str | None = None,
        window_index: int | None = None,
        url_filter: str | None = None,
    ) -> tuple[WindowCandidate | None, str | None]:
        wins = self.find_app_windows(app_name)
        if not wins:
            return None, f"Error: app not found ({app_name})"

        if window_index is not None:
            if window_index < 1 or window_index > len(wins):
                avail = describe_available_windows(wins)
                return (
                    None,
                    f"Error: window index {window_index} out of range for {app_name} (available windows: {avail})",
                )
            return wins[window_index - 1], None

        wf = (window_filter or "").strip().lower()
        uf = (url_filter or "").strip().lower()
        if wf or uf:
            def _matches(w: WindowCandidate, allow_host: bool) -> bool:
                tl = w.title.lower()
                if wf:
                    ok = wf in tl
                    if not ok and allow_host:
                        h = extract_url_host(wf)
                        ok = bool(h and h in tl)
                    if not ok:
                        return False
                if uf:
                    ok = uf in tl
                    if not ok and allow_host:
                        h = extract_url_host(uf)
                        ok = bool(h and h in tl)
                    if not ok:
                        return False
                return True

            match = next((w for w in wins if _matches(w, False)), None)
            if match is None:
                match = next((w for w in wins if _matches(w, True)), None)
            if match is None:
                avail = describe_available_windows(wins)
                desc = (
                    f'window="{window_filter}" url="{url_filter}"'
                    if (wf and uf)
                    else f'"{window_filter or url_filter}"'
                )
                return (
                    None,
                    f"Error: window matching {desc} not found in {app_name} (available windows: {avail})",
                )
            return match, None

        target_low = app_name.strip().lower()
        preferred = (
            next((w for w in wins if w.title.lower() == target_low), None)
            or next((w for w in wins if target_low in w.title.lower()), None)
            or next((w for w in wins if not w.is_iconic and w.title), None)
            or wins[0]
        )
        return preferred, None

    def send_message_timeout(
        self,
        hwnd: int,
        msg: int,
        wparam: int = 0,
        lparam: int = 0,
        timeout_ms: int = 1500,
    ) -> int:
        apis = self._load()
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        user32 = apis["user32"]

        result = apis["DWORD_PTR"](0)
        ctypes.set_last_error(0)
        ok = user32.SendMessageTimeoutW(
            wintypes.HWND(int(hwnd)),
            wintypes.UINT(msg),
            apis["WPARAM"](wparam),
            apis["LPARAM"](lparam),
            _SMTO_BLOCK | _SMTO_ABORTIFHUNG,
            wintypes.UINT(timeout_ms),
            ctypes.byref(result),
        )
        if not ok:
            err = ctypes.get_last_error()
            if err == _ERROR_ACCESS_DENIED:
                raise UnsupportedBackgroundControlError(
                    "Access denied (UIPI/UAC elevation boundary): cannot send background message to elevated window."
                )
            raise OSError(err, f"SendMessageTimeoutW(hwnd={hwnd}, msg=0x{msg:04x}) failed: err={err}")
        return int(result.value)

    def send_text_timeout(self, hwnd: int, text: str, timeout_ms: int = 1500) -> int:
        apis = self._load()
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        user32 = apis["user32"]

        buf = ctypes.create_unicode_buffer(text)
        addr = ctypes.cast(buf, ctypes.c_void_p).value or 0
        result = apis["DWORD_PTR"](0)
        ctypes.set_last_error(0)
        ok = user32.SendMessageTimeoutW(
            wintypes.HWND(int(hwnd)),
            wintypes.UINT(_WM_SETTEXT),
            apis["WPARAM"](0),
            apis["LPARAM"](addr),
            _SMTO_BLOCK | _SMTO_ABORTIFHUNG,
            wintypes.UINT(timeout_ms),
            ctypes.byref(result),
        )
        if not ok:
            err = ctypes.get_last_error()
            if err == _ERROR_ACCESS_DENIED:
                raise UnsupportedBackgroundControlError(
                    "Access denied (UIPI/UAC elevation boundary): cannot set text on elevated window."
                )
            raise OSError(err, f"WM_SETTEXT failed on hwnd={hwnd}: err={err}")
        return int(result.value)

    def find_child_hwnd_at_point(self, top_hwnd: int, screen_x: int, screen_y: int) -> int:
        """Strictly occluded window-scoped hit-testing inside ``top_hwnd`` (never WindowFromPoint)."""
        apis = self._load()
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        user32 = apis["user32"]

        cur = int(top_hwnd)
        for _ in range(16):
            pt = wintypes.POINT(int(screen_x), int(screen_y))
            if not user32.ScreenToClient(wintypes.HWND(cur), ctypes.byref(pt)):
                break
            nxt = user32.ChildWindowFromPointEx(
                wintypes.HWND(cur),
                pt,
                _CWP_SKIPINVISIBLE | _CWP_SKIPDISABLED,
            )
            nxt_int = int(nxt or 0)
            if not nxt_int or nxt_int == cur:
                break
            cur = nxt_int
        return cur if cur != int(top_hwnd) else 0

    def win32_control_click(self, child_hwnd: int, top_hwnd: int) -> bool:
        if not child_hwnd or child_hwnd == top_hwnd:
            return False
        cls_name = self.get_class_name(child_hwnd)
        if cls_name.lower() != "button":
            return False
        style = self.get_window_style(child_hwnd)
        button_type = style & _BS_TYPEMASK
        if button_type == _BS_OWNERDRAW:
            raise UnsupportedBackgroundControlError(
                f"Owner-drawn Win32 Button (BS_OWNERDRAW, hwnd={child_hwnd}) does not support background control."
            )
        # BM_CLICK and the classic UIA Invoke provider synthesize button input,
        # which can activate the parent window. Notify the owner directly instead.
        # Only emulate state transitions whose standard Button semantics are known.
        if button_type not in (0, 1, 2, 3, 5, 6):
            raise UnsupportedBackgroundControlError(
                f"Win32 Button style {button_type} has no verified background command path."
            )
        if button_type in (3, 6):  # BS_AUTOCHECKBOX / BS_AUTO3STATE
            current = self.send_message_timeout(child_hwnd, _BM_GETCHECK)
            next_state = (current + 1) % (3 if button_type == 6 else 2)
            self.send_message_timeout(child_hwnd, _BM_SETCHECK, next_state)
        apis = self._load()
        user32, wintypes = apis["user32"], apis["wintypes"]
        parent = int(user32.GetParent(wintypes.HWND(child_hwnd)) or 0)
        if not parent:
            return False
        ctrl_id = int(user32.GetDlgCtrlID(wintypes.HWND(child_hwnd))) & 0xFFFF
        self.send_message_timeout(parent, _WM_COMMAND, ctrl_id, child_hwnd)  # BN_CLICKED = 0
        return True

    def win32_control_set_text(self, child_hwnd: int, top_hwnd: int, value: str) -> bool:
        if not child_hwnd or child_hwnd == top_hwnd:
            return False
        cls_low = self.get_class_name(child_hwnd).lower()
        if cls_low not in _WIN32_EDIT_CLASSES:
            return False
        self.send_text_timeout(child_hwnd, value)
        want_clean = clean_text(value)
        readback = self.get_control_text(child_hwnd)
        if clean_text(readback) == want_clean:
            return True
        if cls_low.startswith("richedit"):
            apis = self._load()
            ctypes = apis["ctypes"]
            self.send_message_timeout(child_hwnd, _EM_SETSEL, 0, -1)
            buf = ctypes.create_unicode_buffer(value)
            addr = ctypes.cast(buf, ctypes.c_void_p).value or 0
            self.send_message_timeout(child_hwnd, _EM_REPLACESEL, 0, addr)
            readback = self.get_control_text(child_hwnd)
            return clean_text(readback) == want_clean
        return False

    def win32_control_select(self, child_hwnd: int, top_hwnd: int, item_value: str) -> bool:
        if not child_hwnd or child_hwnd == top_hwnd:
            return False
        apis = self._load()
        ctypes = apis["ctypes"]
        user32 = apis["user32"]
        wintypes = apis["wintypes"]

        cls_low = self.get_class_name(child_hwnd).lower()
        if cls_low == "combobox":
            find_msg, sel_msg, notif = _CB_FINDSTRINGEXACT, _CB_SETCURSEL, _CBN_SELCHANGE
        elif cls_low == "listbox":
            find_msg, sel_msg, notif = _LB_FINDSTRINGEXACT, _LB_SETCURSEL, _LBN_SELCHANGE
        else:
            return False

        buf = ctypes.create_unicode_buffer(item_value)
        addr = ctypes.cast(buf, ctypes.c_void_p).value or 0
        idx = self.send_message_timeout(child_hwnd, find_msg, ctypes.c_size_t(-1).value, addr)
        if idx < 0 or ctypes.c_ssize_t(idx).value < 0 or idx in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
            return False
        self.send_message_timeout(child_hwnd, sel_msg, idx, 0)
        parent = int(user32.GetParent(wintypes.HWND(int(child_hwnd))) or top_hwnd)
        ctrl_id = int(user32.GetDlgCtrlID(wintypes.HWND(int(child_hwnd)))) & 0xFFFF
        wparam = ((notif & 0xFFFF) << 16) | ctrl_id
        self.send_message_timeout(parent, _WM_COMMAND, wparam, int(child_hwnd))
        return True

    def win32_scroll_hwnd(self, hwnd: int, x: int, y: int, dx: int, dy: int) -> None:
        if not hwnd:
            raise UnsupportedBackgroundControlError("Cannot scroll invalid window handle")
        if dy != 0:
            delta = 120 if dy > 0 else -120
            wparam = (delta & 0xFFFF) << 16
            lparam = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
            self.send_message_timeout(hwnd, _WM_MOUSEWHEEL, wparam, lparam)
        if dx != 0:
            delta = 120 if dx > 0 else -120
            wparam = (delta & 0xFFFF) << 16
            lparam = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
            self.send_message_timeout(hwnd, _WM_MOUSEHWHEEL, wparam, lparam)

    def win32_menu_invoke(self, top_hwnd: int, path: list[str]) -> bool:
        if not top_hwnd or not path:
            return False
        apis = self._load()
        ctypes = apis["ctypes"]
        wintypes = apis["wintypes"]
        user32 = apis["user32"]

        hmenu = user32.GetMenu(wintypes.HWND(int(top_hwnd)))
        if not hmenu:
            return False

        cur_menu = hmenu
        for depth, segment in enumerate(path):
            seg_low = segment.strip().lower()
            count = int(user32.GetMenuItemCount(cur_menu))
            if count <= 0:
                return False
            matched_idx: int | None = None
            for idx in range(count):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetMenuStringW(cur_menu, idx, buf, 256, 0x0400)  # MF_BYPOSITION
                label = buf.value.replace("&", "").split("\t", 1)[0].strip().lower()
                if label == seg_low or (seg_low and seg_low in label):
                    matched_idx = idx
                    break
            if matched_idx is None:
                return False
            if depth == len(path) - 1:
                menu_id = int(user32.GetMenuItemID(cur_menu, matched_idx))
                if menu_id == 0xFFFFFFFF:
                    return False
                self.send_message_timeout(top_hwnd, _WM_COMMAND, menu_id, 0)
                return True
            cur_menu = user32.GetSubMenu(cur_menu, matched_idx)
            if not cur_menu:
                return False
        return False


class UiaEngineState:
    """Thread-safe shared state for Windows UIA desktop sessions (aligned with Mac EngineState)."""

    def __init__(self, max_ref_cache: int = 4000) -> None:
        self.lock = threading.RLock()
        self.max_ref_cache = max_ref_cache
        self.next_uid_counter = 1
        self.runtime_id_to_uid: dict[tuple[Any, ...], str] = {}
        self.struct_key_to_uid: dict[str, str] = {}
        self.uid_to_element: dict[str, Any] = {}
        self.uid_to_record: dict[str, NodeRecord] = {}
        self.uid_order: list[str] = []

        self.window_baselines: dict[str, list[NodeRecord]] = {}
        self.window_crc: dict[str, str] = {}
        self.latest_window_nodes: dict[str, list[NodeRecord]] = {}
        self.latest_window_elements: dict[str, list[Any]] = {}
        self.latest_ocr_records: dict[str, list[NodeRecord]] = {}
        self.last_reported_win_origin: dict[str, tuple[int, int]] = {}
        self.window_synced_seq: dict[str, int] = {}
        self.app_pid_by_key: dict[str, int] = {}
        self.pruned_web_area_windows: set[str] = set()
        self.documented_apps: set[str] = set()
        self.agent_cursors: dict[str, VirtualCursorState] = {}

        self.pid_mutation_seq: dict[int, int] = {}
        self.structural_dirty_pids: set[int] = set()
        self.registered_handler_pids: set[int] = set()

    def current_pid_seq(self, pid: int) -> int:
        with self.lock:
            return self.pid_mutation_seq.get(pid, 0)

    def record_property_mutation(self, pid: int) -> None:
        with self.lock:
            self.pid_mutation_seq[pid] = self.pid_mutation_seq.get(pid, 0) + 1

    def record_structure_mutation(self, pid: int) -> None:
        with self.lock:
            self.pid_mutation_seq[pid] = self.pid_mutation_seq.get(pid, 0) + 1
            self.structural_dirty_pids.add(pid)

    def handle_pid_change(self, win_key: str, old_pid: int, new_pid: int) -> None:
        with self.lock:
            win_prefix = f"{win_key}|"
            uids_to_evict = [
                uid for s_key, uid in self.struct_key_to_uid.items() if s_key.startswith(win_prefix)
            ]
            for uid in uids_to_evict:
                self.uid_to_element.pop(uid, None)
                self.uid_to_record.pop(uid, None)
            self.runtime_id_to_uid = {
                rk: uid
                for rk, uid in self.runtime_id_to_uid.items()
                if rk[0] != old_pid
            }
            self.latest_window_nodes.pop(win_key, None)
            self.latest_window_elements.pop(win_key, None)
            self.window_synced_seq.pop(win_key, None)
            self.registered_handler_pids.discard(old_pid)
            self.app_pid_by_key[win_key] = new_pid

    def register_element(
        self,
        el: Any,
        *,
        pid: int,
        runtime_id: tuple[int, ...],
        struct_key: str,
        used_in_pass: set[str],
    ) -> str:
        with self.lock:
            rt_key = (pid, runtime_id) if runtime_id else None
            uid: str | None = None
            if rt_key is not None:
                cand = self.runtime_id_to_uid.get(rt_key)
                if cand is not None and cand not in used_in_pass:
                    uid = cand
            if uid is None:
                cand = self.struct_key_to_uid.get(struct_key)
                if cand is not None and cand not in used_in_pass:
                    uid = cand
            if uid is None:
                uid = f"@a{self.next_uid_counter}"
                self.next_uid_counter += 1

            used_in_pass.add(uid)
            if rt_key is not None:
                self.runtime_id_to_uid[rt_key] = uid
            self.struct_key_to_uid[struct_key] = uid
            self.uid_to_element[uid] = el
            self.uid_order.append(uid)
            if len(self.uid_order) > self.max_ref_cache:
                evicted = self.uid_order.pop(0)
                if evicted not in self.uid_order:
                    self.uid_to_element.pop(evicted, None)
                    self.uid_to_record.pop(evicted, None)
            return uid

    def reset(self, agent: str | None = None) -> None:
        with self.lock:
            if agent and agent not in ("default", "all"):
                prefix = f"{agent}|"
                self.window_baselines = {
                    k: v for k, v in self.window_baselines.items() if not k.startswith(prefix)
                }
                self.window_crc = {
                    k: v for k, v in self.window_crc.items() if not k.startswith(prefix)
                }
                self.documented_apps = {d for d in self.documented_apps if not d.startswith(prefix)}
                self.agent_cursors.pop(agent, None)
                return

            self.next_uid_counter = 1
            self.runtime_id_to_uid.clear()
            self.struct_key_to_uid.clear()
            self.uid_to_element.clear()
            self.uid_to_record.clear()
            self.uid_order.clear()
            self.window_baselines.clear()
            self.window_crc.clear()
            self.latest_window_nodes.clear()
            self.latest_window_elements.clear()
            self.latest_ocr_records.clear()
            self.last_reported_win_origin.clear()
            self.window_synced_seq.clear()
            self.app_pid_by_key.clear()
            self.pruned_web_area_windows.clear()
            self.documented_apps.clear()
            self.agent_cursors.clear()
            self.structural_dirty_pids.clear()
            self.registered_handler_pids.clear()


class UiaBackend:
    """COM MTA-backed Windows UIA inspection & background-only action engine."""

    def __init__(self) -> None:
        self.com = ComMtaThread()
        self.win32 = Win32Helper()
        self.state = UiaEngineState()
        self._cache_req: Any = None
        self._prop_handler: Any = None
        self._struct_handler: Any = None

    def _get_cache_request(self, uia: Any) -> Any:
        if self._cache_req is not None:
            return self._cache_req
        uia_mod = self.com.uia_module
        req = uia.CreateCacheRequest()
        tree_scope = getattr(uia_mod, "TreeScope_Element", 1) | getattr(uia_mod, "TreeScope_Children", 2)
        req.TreeScope = tree_scope
        req.AutomationElementMode = getattr(uia_mod, "AutomationElementMode_Full", 1)

        prop_names = (
            "UIA_NamePropertyId",
            "UIA_ControlTypePropertyId",
            "UIA_AutomationIdPropertyId",
            "UIA_ClassNamePropertyId",
            "UIA_BoundingRectanglePropertyId",
            "UIA_IsEnabledPropertyId",
            "UIA_IsOffscreenPropertyId",
            "UIA_ProcessIdPropertyId",
            "UIA_NativeWindowHandlePropertyId",
            "UIA_LabeledByPropertyId",
            "UIA_LegacyIAccessibleNamePropertyId",
            "UIA_LegacyIAccessibleValuePropertyId",
            "UIA_ValueValuePropertyId",
            "UIA_ValueIsReadOnlyPropertyId",
            "UIA_ToggleToggleStatePropertyId",
            "UIA_SelectionItemIsSelectedPropertyId",
            "UIA_ExpandCollapseExpandCollapseStatePropertyId",
            "UIA_RangeValueValuePropertyId",
            "UIA_IsInvokePatternAvailablePropertyId",
            "UIA_IsValuePatternAvailablePropertyId",
            "UIA_IsTogglePatternAvailablePropertyId",
            "UIA_IsSelectionItemPatternAvailablePropertyId",
            "UIA_IsExpandCollapsePatternAvailablePropertyId",
            "UIA_IsScrollPatternAvailablePropertyId",
            "UIA_IsRangeValuePatternAvailablePropertyId",
            "UIA_IsTextPatternAvailablePropertyId",
            "UIA_IsWindowPatternAvailablePropertyId",
            "UIA_IsLegacyIAccessiblePatternAvailablePropertyId",
        )
        for pname in prop_names:
            pid = getattr(uia_mod, pname, None)
            if pid is not None:
                try:
                    req.AddProperty(pid)
                except Exception:
                    pass

        pat_names = (
            "UIA_InvokePatternId",
            "UIA_ValuePatternId",
            "UIA_TogglePatternId",
            "UIA_SelectionItemPatternId",
            "UIA_ExpandCollapsePatternId",
            "UIA_ScrollPatternId",
            "UIA_RangeValuePatternId",
            "UIA_TextPatternId",
            "UIA_WindowPatternId",
            "UIA_LegacyIAccessiblePatternId",
        )
        for pat_name in pat_names:
            pat_id = getattr(uia_mod, pat_name, None)
            if pat_id is not None:
                try:
                    req.AddPattern(pat_id)
                except Exception:
                    pass

        self._cache_req = req
        return req

    def _ensure_event_handlers_for_window(self, uia: Any, root_el: Any, pid: int) -> None:
        with self.state.lock:
            if pid in self.state.registered_handler_pids:
                return
            self.state.registered_handler_pids.add(pid)

        try:
            import comtypes
            from comtypes.automation import VT_EMPTY

            uia_mod = self.com.uia_module
            state_ref = self.state

            if self._prop_handler is None:

                class _PropertyChangedHandler(comtypes.COMObject):  # type: ignore[misc]
                    _com_interfaces_ = [uia_mod.IUIAutomationPropertyChangedEventHandler]

                    def HandlePropertyChangedEvent(
                        self, sender: Any, propertyId: Any, newValue: Any
                    ) -> int:
                        try:
                            el_pid = 0
                            if sender is not None:
                                try:
                                    el_pid = int(sender.CurrentProcessId or 0)
                                except Exception:
                                    el_pid = 0
                            state_ref.record_property_mutation(el_pid or pid)
                        finally:
                            try:
                                newValue.vt = VT_EMPTY
                            except Exception:
                                pass
                        return 0

                self._prop_handler = _PropertyChangedHandler()

            if self._struct_handler is None:

                class _StructureChangedHandler(comtypes.COMObject):  # type: ignore[misc]
                    _com_interfaces_ = [uia_mod.IUIAutomationStructureChangedEventHandler]

                    def HandleStructureChangedEvent(
                        self, sender: Any, changeType: Any, runtimeId: Any
                    ) -> int:
                        _ = (changeType, runtimeId)
                        el_pid = 0
                        if sender is not None:
                            try:
                                el_pid = int(sender.CurrentProcessId or 0)
                            except Exception:
                                el_pid = 0
                        state_ref.record_structure_mutation(el_pid or pid)
                        return 0

                self._struct_handler = _StructureChangedHandler()

            subtree = getattr(uia_mod, "TreeScope_Subtree", 7)
            prop_ids = [
                pid_val
                for pid_val in (
                    getattr(uia_mod, "UIA_NamePropertyId", None),
                    getattr(uia_mod, "UIA_ValueValuePropertyId", None),
                    getattr(uia_mod, "UIA_ToggleToggleStatePropertyId", None),
                    getattr(uia_mod, "UIA_IsEnabledPropertyId", None),
                )
                if pid_val is not None
            ]
            if prop_ids:
                uia.AddPropertyChangedEventHandler(
                    root_el,
                    subtree,
                    None,
                    self._prop_handler,
                    prop_ids,
                )
            uia.AddStructureChangedEventHandler(root_el, subtree, None, self._struct_handler)
        except Exception:
            # Event handlers are an optimization; never fail tree walk if target rejects registration.
            pass

    @staticmethod
    def _is_access_denied_com(exc: BaseException) -> bool:
        hresult = getattr(exc, "hresult", None)
        if hresult is not None and int(hresult) == _E_ACCESSDENIED_HRESULT:
            return True
        msg = str(exc).lower()
        return "access is denied" in msg or "0x80070005" in msg

    @staticmethod
    def _is_stale_com(exc: BaseException) -> bool:
        hresult = getattr(exc, "hresult", None)
        if hresult is not None and int(hresult) in (_UIA_E_ELEMENTNOTAVAILABLE, _RPC_E_SERVER_UNAVAILABLE):
            return True
        msg = str(exc).lower()
        return "0x80040201" in msg or "0x800706ba" in msg or "element not available" in msg

    def _safe_cached_str(self, el: Any, attr: str) -> str:
        try:
            return clean_text(getattr(el, attr))
        except Exception:
            return ""

    def _safe_cached_int(self, el: Any, attr: str, default: int = 0) -> int:
        try:
            v = getattr(el, attr)
            return int(v) if v is not None else default
        except Exception:
            return default

    def _safe_cached_bool(self, el: Any, attr: str, default: bool = False) -> bool:
        try:
            v = getattr(el, attr)
            return bool(v) if v is not None else default
        except Exception:
            return default

    def _read_cached_rect(self, el: Any) -> tuple[int, int, int, int]:
        try:
            r = el.CachedBoundingRectangle
            x = int(r.left)
            y = int(r.top)
            w = max(0, int(r.right) - x)
            h = max(0, int(r.bottom) - y)
            return x, y, w, h
        except Exception:
            return 0, 0, 0, 0

    def _extract_cached_value(
        self,
        el: Any,
        uia_mod: Any,
        role: str,
        *,
        child_hwnd: int = 0,
        class_name: str = "",
    ) -> str:
        val = ""
        try:
            if getattr(el, "CachedIsValuePatternAvailable", False):
                raw_vp = el.GetCachedPattern(uia_mod.UIA_ValuePatternId)
                if raw_vp:
                    vp = raw_vp.QueryInterface(uia_mod.IUIAutomationValuePattern)
                    val = clean_text(vp.CachedValue)
        except Exception:
            pass
        if not val:
            val = self._safe_cached_str(el, "CachedLegacyIAccessibleValue")
        if not val and role == "checkbox":
            try:
                if getattr(el, "CachedIsTogglePatternAvailable", False):
                    raw_tp = el.GetCachedPattern(uia_mod.UIA_TogglePatternId)
                    if raw_tp:
                        tp = raw_tp.QueryInterface(uia_mod.IUIAutomationTogglePattern)
                        tstate = int(tp.CachedToggleState)
                        val = "1" if tstate == 1 else ("0" if tstate == 0 else "mixed")
            except Exception:
                pass
        if not val and role in ("row", "radiobutton"):
            try:
                if getattr(el, "CachedIsSelectionItemPatternAvailable", False):
                    raw_sp = el.GetCachedPattern(uia_mod.UIA_SelectionItemPatternId)
                    if raw_sp:
                        sp = raw_sp.QueryInterface(uia_mod.IUIAutomationSelectionItemPattern)
                        if bool(sp.CachedIsSelected):
                            val = "selected"
            except Exception:
                pass
        if not val and role in ("document", "textfield", "textarea"):
            txt_iface = getattr(uia_mod, "IUIAutomationTextPattern", None)
            txt_pat_id = getattr(uia_mod, "UIA_TextPatternId", None)
            if txt_iface is not None and txt_pat_id is not None:
                try:
                    has_text_pat = bool(getattr(el, "CachedIsTextPatternAvailable", False))
                    raw_txt = el.GetCachedPattern(txt_pat_id) if has_text_pat else None
                    if not raw_txt and (has_text_pat or role == "document"):
                        raw_txt = el.GetCurrentPattern(txt_pat_id)
                    if raw_txt:
                        tp = raw_txt.QueryInterface(txt_iface)
                        doc_range = tp.DocumentRange
                        if doc_range is not None:
                            val = clean_text(doc_range.GetText(500))
                except Exception:
                    pass
        if not val and role in ("document", "textfield", "textarea") and child_hwnd:
            cls_low = class_name.strip().lower() or self.win32.get_class_name(child_hwnd).lower()
            if cls_low in _WIN32_EDIT_CLASSES:
                try:
                    if (self.win32.get_window_style(child_hwnd) & _ES_PASSWORD) == 0:
                        val = clean_text(self.win32.get_control_text(child_hwnd))[:500]
                except Exception:
                    pass
        return val

    def _extract_label(
        self,
        el: Any,
        *,
        role: str,
        automation_id: str,
        preceding_static: str,
    ) -> str:
        name = self._safe_cached_str(el, "CachedName")
        if name:
            return name
        try:
            labeled_by = el.CachedLabeledBy
            if labeled_by is not None:
                lb_name = self._safe_cached_str(labeled_by, "CachedName")
                if lb_name:
                    return lb_name
        except Exception:
            pass
        legacy_name = self._safe_cached_str(el, "CachedLegacyIAccessibleName")
        if legacy_name:
            return legacy_name
        if role in _LABEL_ASSOC_ROLES and preceding_static:
            return preceding_static
        if automation_id and not automation_id.isdigit():
            return automation_id
        return ""

    def walk_window(
        self,
        hwnd: int,
        win_key: str,
        pid: int,
        *,
        query: str | None = None,
        skip_web_area: bool = False,
        max_elements: int = 300,
        max_visited: int = 2800,
        max_depth: int = 18,
    ) -> tuple[list[NodeRecord], list[Any]]:
        def _walk(uia: Any) -> tuple[list[NodeRecord], list[Any]]:
            uia_mod = self.com.uia_module
            cache_req = self._get_cache_request(uia)
            try:
                root_el = uia.ElementFromHandleBuildCache(int(hwnd), cache_req)
            except Exception as exc:
                if self._is_access_denied_com(exc):
                    raise UnsupportedBackgroundControlError(
                        "Access denied (UIPI/UAC elevation boundary): cannot inspect elevated window via UIA."
                    ) from exc
                raise

            self._ensure_event_handlers_for_window(uia, root_el, pid)
            walker = uia.ControlViewWalker
            q_low = (query or "").strip().lower()

            nodes: list[NodeRecord] = []
            elements: list[Any] = []
            used_uids: set[str] = set()
            occ_counts: dict[tuple[str, str], int] = {}
            visited = 0

            def _visit_children(parent_el: Any, depth: int) -> None:
                nonlocal visited
                if depth > max_depth or visited >= max_visited or len(nodes) >= max_elements:
                    return
                try:
                    child = walker.GetFirstChildElementBuildCache(parent_el, cache_req)
                except Exception:
                    return

                preceding_static = ""
                while child is not None and visited < max_visited and len(nodes) < max_elements:
                    visited += 1
                    ctrl_type = self._safe_cached_int(child, "CachedControlType", 0)
                    cls_name = self._safe_cached_str(child, "CachedClassName")
                    auto_id = self._safe_cached_str(child, "CachedAutomationId")
                    role = map_uia_control_type(ctrl_type, cls_name)

                    if skip_web_area and (
                        ctrl_type == UIA_DocumentControlTypeId
                        or cls_name in ("Chrome_RenderWidgetHostHWND", "MozillaContentWindowClass")
                        or auto_id == "RootWebArea"
                    ):
                        with self.state.lock:
                            self.state.pruned_web_area_windows.add(win_key)
                        try:
                            child = walker.GetNextSiblingElementBuildCache(child, cache_req)
                        except Exception:
                            break
                        continue

                    label = self._extract_label(
                        child,
                        role=role,
                        automation_id=auto_id,
                        preceding_static=preceding_static,
                    )
                    if role == "statictext" and label:
                        preceding_static = label
                    elif role in _LABEL_ASSOC_ROLES:
                        preceding_static = ""
                    else:
                        preceding_static = ""

                    is_offscreen = self._safe_cached_bool(child, "CachedIsOffscreen", False)
                    enabled = self._safe_cached_bool(child, "CachedIsEnabled", True)
                    x, y, w, h = self._read_cached_rect(child)
                    child_hwnd = self._safe_cached_int(child, "CachedNativeWindowHandle", 0)
                    value = self._extract_cached_value(
                        child,
                        uia_mod,
                        role,
                        child_hwnd=child_hwnd,
                        class_name=cls_name,
                    )

                    should_emit = (role in INTERACTIVE_ROLES) or (role == "custom" and bool(label))
                    if is_offscreen and role == "statictext" and not label:
                        should_emit = False
                    if role in ("dialog",) and depth == 0:
                        should_emit = False

                    if should_emit and (not q_low or q_low in label.lower() or q_low in role or q_low in value.lower()):
                        occ_key = (role, label)
                        occ = occ_counts.get(occ_key, 0) + 1
                        occ_counts[occ_key] = occ
                        struct_key = f"{win_key}|{role}|{label}#{occ}"
                        try:
                            rt_id = tuple(int(v) for v in (child.GetRuntimeId() or ()))
                        except Exception:
                            rt_id = ()

                        uid = self.state.register_element(
                            child,
                            pid=pid,
                            runtime_id=rt_id,
                            struct_key=struct_key,
                            used_in_pass=used_uids,
                        )
                        rec = NodeRecord(
                            uid=uid,
                            struct_key=struct_key,
                            role=role,
                            label=label,
                            value=value,
                            enabled=enabled,
                            x=x,
                            y=y,
                            w=w,
                            h=h,
                            runtime_id=rt_id,
                            child_hwnd=child_hwnd,
                            control_type=ctrl_type,
                            class_name=cls_name,
                            automation_id=auto_id,
                        )
                        with self.state.lock:
                            self.state.uid_to_record[uid] = rec
                        nodes.append(rec)
                        elements.append(child)

                    _visit_children(child, depth + 1)
                    try:
                        child = walker.GetNextSiblingElementBuildCache(child, cache_req)
                    except Exception:
                        break

            _visit_children(root_el, 1)
            if skip_web_area:
                with self.state.lock:
                    already_pruned = win_key in self.state.pruned_web_area_windows
                if not already_pruned:
                    if self.win32.has_browser_render_child(hwnd):
                        with self.state.lock:
                            self.state.pruned_web_area_windows.add(win_key)
            return nodes, elements

        return self.com.submit(_walk, timeout=8.0)

    def refresh_dirty_or_walk(
        self,
        hwnd: int,
        win_key: str,
        pid: int,
        *,
        query: str | None = None,
        skip_web_area: bool = False,
        force_walk: bool = False,
    ) -> tuple[list[NodeRecord], list[Any]]:
        with self.state.lock:
            cached_nodes = self.state.latest_window_nodes.get(win_key)
            cached_els = self.state.latest_window_elements.get(win_key)
            cur_seq = self.state.pid_mutation_seq.get(pid, 0)
            synced_seq = self.state.window_synced_seq.get(win_key)
            is_struct_dirty = pid in self.state.structural_dirty_pids

        if (
            not force_walk
            and not query
            and cached_nodes
            and cached_els
            and len(cached_nodes) == len(cached_els)
            and not is_struct_dirty
            and synced_seq == cur_seq
        ):
            return cached_nodes, cached_els

        nodes, els = self.walk_window(
            hwnd,
            win_key,
            pid,
            query=query,
            skip_web_area=skip_web_area,
        )
        if not query:
            with self.state.lock:
                self.state.structural_dirty_pids.discard(pid)
                self.state.window_synced_seq[win_key] = self.state.pid_mutation_seq.get(pid, 0)
                if nodes:
                    self.state.latest_window_nodes[win_key] = nodes
                    self.state.latest_window_elements[win_key] = els
        return nodes, els

    def _ensure_not_unsupported_control(self, rec: NodeRecord | None) -> None:
        if rec is None:
            return
        if rec.class_name == "Chrome_RenderWidgetHostHWND":
            raise UnsupportedBackgroundControlError(
                "Chrome_RenderWidgetHostHWND cannot be controlled via background UIA/Win32 messages; "
                "use surface='web' (CDP / MV3 extension bridge)."
            )
        if rec.child_hwnd:
            cls_low = self.win32.get_class_name(rec.child_hwnd).lower()
            if cls_low == "button":
                style = self.win32.get_window_style(rec.child_hwnd)
                if (style & _BS_TYPEMASK) == _BS_OWNERDRAW:
                    raise UnsupportedBackgroundControlError(
                        f"Owner-drawn Win32 Button (BS_OWNERDRAW, hwnd={rec.child_hwnd}) "
                        "does not support background control."
                    )

    def _get_pattern(self, el: Any, pattern_id: int, iface: Any) -> Any | None:
        try:
            raw = el.GetCurrentPattern(pattern_id)
            if raw:
                return raw.QueryInterface(iface)
        except Exception as exc:
            if self._is_access_denied_com(exc):
                raise UnsupportedBackgroundControlError(
                    "Access denied (UIPI/UAC elevation boundary): cannot acquire UIA pattern."
                ) from exc
            if self._is_stale_com(exc):
                raise
        return None

    def _verify_live_enabled(self, el: Any, rec: NodeRecord | None) -> None:
        try:
            live_enabled = bool(el.CurrentIsEnabled)
        except Exception as exc:
            if self._is_access_denied_com(exc):
                raise UnsupportedBackgroundControlError(
                    "Access denied (UIPI/UAC elevation boundary) checking control state."
                ) from exc
            raise
        if not live_enabled:
            label = (rec.label if rec and rec.label else None) or (rec.uid if rec else "control")
            uid = rec.uid if rec else ""
            raise RuntimeError(f"target control '{label}' ({uid}) is disabled (IsEnabled=False)")

    def perform_element_action(
        self,
        op: str,
        el: Any,
        rec: NodeRecord | None,
        *,
        top_hwnd: int,
        pid: int,
        win_key: str,
        value: str | None = None,
        skip_web_area: bool = False,
        _retried_stale: bool = False,
    ) -> None:
        self._ensure_not_unsupported_control(rec)

        def _exec(uia: Any) -> None:
            _ = uia
            uia_mod = self.com.uia_module
            self._verify_live_enabled(el, rec)
            child_hwnd = rec.child_hwnd if rec else 0
            if not child_hwnd:
                try:
                    child_hwnd = int(el.CurrentNativeWindowHandle or 0)
                except Exception:
                    child_hwnd = 0

            if op == "click":
                if self.win32.win32_control_click(child_hwnd, top_hwnd):
                    return
                if rec is not None and rec.role == "row":
                    # A standard ListBox item has no HWND of its own. Its UIA
                    # SelectionItem provider can require focus; use the owning
                    # ListBox's selection message and notification in that case.
                    parent_el = uia.ControlViewWalker.GetParentElement(el)
                    if parent_el is not None:
                        parent_hwnd = int(parent_el.CurrentNativeWindowHandle or 0)
                        if self.win32.win32_control_select(parent_hwnd, top_hwnd, rec.label):
                            return
                for pat_id, iface_name, method in (
                    (uia_mod.UIA_InvokePatternId, "IUIAutomationInvokePattern", "Invoke"),
                    (uia_mod.UIA_TogglePatternId, "IUIAutomationTogglePattern", "Toggle"),
                    (uia_mod.UIA_SelectionItemPatternId, "IUIAutomationSelectionItemPattern", "Select"),
                ):
                    iface = getattr(uia_mod, iface_name, None)
                    if iface is None:
                        continue
                    pat = self._get_pattern(el, pat_id, iface)
                    if pat is not None:
                        getattr(pat, method)()
                        return

                ec_iface = getattr(uia_mod, "IUIAutomationExpandCollapsePattern", None)
                if ec_iface is not None:
                    ec_pat = self._get_pattern(el, uia_mod.UIA_ExpandCollapsePatternId, ec_iface)
                    if ec_pat is not None:
                        state_val = int(ec_pat.CurrentExpandCollapseState)
                        if state_val == 0:  # Collapsed
                            ec_pat.Expand()
                        else:
                            ec_pat.Collapse()
                        return

                if rec is not None and rec.role in _LEGACY_ACTION_ROLES:
                    leg_iface = getattr(uia_mod, "IUIAutomationLegacyIAccessiblePattern", None)
                    if leg_iface is not None:
                        leg_pat = self._get_pattern(el, uia_mod.UIA_LegacyIAccessiblePatternId, leg_iface)
                        if leg_pat is not None:
                            try:
                                leg_pat.DoDefaultAction()
                                return
                            except Exception as exc:
                                if self._is_access_denied_com(exc):
                                    raise UnsupportedBackgroundControlError(
                                        "Access denied (UIPI/UAC elevation boundary) on DoDefaultAction."
                                    ) from exc

                if self.win32.win32_control_click(child_hwnd, top_hwnd):
                    return

                raise UnsupportedBackgroundControlError(
                    f"Control {rec.uid if rec else ''} (role={rec.role if rec else 'unknown'}, "
                    f"class={rec.class_name if rec else ''!r}) has no supported background UIA pattern or safe Win32 click message."
                )

            if op == "set":
                val_str = "" if value is None else str(value)
                want_clean = clean_text(val_str)
                if self.win32.win32_control_set_text(child_hwnd, top_hwnd, val_str):
                    return

                def _readback_matches() -> bool:
                    if child_hwnd and clean_text(self.win32.get_control_text(child_hwnd)) == want_clean:
                        return True
                    txt_iface = getattr(uia_mod, "IUIAutomationTextPattern", None)
                    txt_pat_id = getattr(uia_mod, "UIA_TextPatternId", None)
                    if txt_iface is not None and txt_pat_id is not None:
                        try:
                            tp = self._get_pattern(el, txt_pat_id, txt_iface)
                            if tp is not None:
                                doc_range = tp.DocumentRange
                                if doc_range is not None:
                                    got_txt = clean_text(doc_range.GetText(len(val_str) + 64))
                                    if got_txt == want_clean:
                                        return True
                        except Exception:
                            pass
                    return False

                val_iface = getattr(uia_mod, "IUIAutomationValuePattern", None)
                if val_iface is not None:
                    vp = self._get_pattern(el, uia_mod.UIA_ValuePatternId, val_iface)
                    if vp is not None and not bool(vp.CurrentIsReadOnly):
                        vp.SetValue(val_str)
                        readback = clean_text(vp.CurrentValue)
                        if readback == want_clean or _readback_matches():
                            return

                if rec is not None and rec.role == "slider":
                    rng_iface = getattr(uia_mod, "IUIAutomationRangeValuePattern", None)
                    if rng_iface is not None:
                        rp = self._get_pattern(el, uia_mod.UIA_RangeValuePatternId, rng_iface)
                        if rp is not None:
                            rp.SetValue(float(val_str))
                            return

                if self.win32.win32_control_set_text(child_hwnd, top_hwnd, val_str):
                    return
                if _readback_matches():
                    return

                raise UnsupportedBackgroundControlError(
                    f"Control {rec.uid if rec else ''} (role={rec.role if rec else 'unknown'}, "
                    f"class={rec.class_name if rec else ''!r}) does not support background ValuePattern or Win32 WM_SETTEXT."
                )

            if op == "toggle":
                tp_iface = getattr(uia_mod, "IUIAutomationTogglePattern", None)
                if tp_iface is not None:
                    tp = self._get_pattern(el, uia_mod.UIA_TogglePatternId, tp_iface)
                    if tp is not None:
                        if value is not None:
                            desired = str(value).strip().lower() in ("1", "true", "on", "yes")
                            cur_on = int(tp.CurrentToggleState) == 1
                            if cur_on != desired:
                                tp.Toggle()
                        else:
                            tp.Toggle()
                        return
                if self.win32.win32_control_click(child_hwnd, top_hwnd):
                    return
                raise UnsupportedBackgroundControlError(
                    f"Control {rec.uid if rec else ''} does not support background TogglePattern."
                )

            if op == "select":
                sp_iface = getattr(uia_mod, "IUIAutomationSelectionItemPattern", None)
                if sp_iface is not None:
                    sp = self._get_pattern(el, uia_mod.UIA_SelectionItemPatternId, sp_iface)
                    if sp is not None:
                        sp.Select()
                        return
                if value is not None:
                    if self.win32.win32_control_select(child_hwnd, top_hwnd, str(value)):
                        return
                    # Try matching child UIA ListItem by name
                    walker = uia.ControlViewWalker
                    child = walker.GetFirstChildElement(el)
                    want = str(value).strip().lower()
                    while child is not None:
                        c_name = clean_text(child.CurrentName).lower()
                        if c_name == want or want in c_name:
                            csp = self._get_pattern(child, uia_mod.UIA_SelectionItemPatternId, sp_iface) if sp_iface else None
                            if csp is not None:
                                csp.Select()
                                return
                        child = walker.GetNextSiblingElement(child)
                raise UnsupportedBackgroundControlError(
                    f"Control {rec.uid if rec else ''} does not support background SelectionItemPattern."
                )

            if op in ("expand", "collapse"):
                ec_iface = getattr(uia_mod, "IUIAutomationExpandCollapsePattern", None)
                if ec_iface is not None:
                    ec = self._get_pattern(el, uia_mod.UIA_ExpandCollapsePatternId, ec_iface)
                    if ec is not None:
                        if op == "expand":
                            ec.Expand()
                        else:
                            ec.Collapse()
                        return
                raise UnsupportedBackgroundControlError(
                    f"Control {rec.uid if rec else ''} does not support ExpandCollapsePattern."
                )

            raise UnsupportedBackgroundControlError(f"Unsupported background element op: {op!r}")

        try:
            self.com.submit(_exec, timeout=8.0)
        except UnsupportedBackgroundControlError:
            raise
        except Exception as exc:
            if self._is_access_denied_com(exc):
                raise UnsupportedBackgroundControlError(
                    "Access denied (UIPI/UAC elevation boundary): cannot control elevated window in background."
                ) from exc
            if self._is_stale_com(exc):
                if not self.win32.is_process_alive(pid) or not self.win32.is_window_valid(top_hwnd):
                    raise RuntimeError("Error: target window closed or stale") from exc
                if not _retried_stale and rec is not None:
                    nodes, els = self.walk_window(
                        top_hwnd,
                        win_key,
                        pid,
                        skip_web_area=skip_web_area,
                    )
                    with self.state.lock:
                        self.state.latest_window_nodes[win_key] = nodes
                        self.state.latest_window_elements[win_key] = els
                        refreshed_el = self.state.uid_to_element.get(rec.uid)
                        refreshed_rec = self.state.uid_to_record.get(rec.uid)
                    if refreshed_el is not None:
                        self.perform_element_action(
                            op,
                            refreshed_el,
                            refreshed_rec,
                            top_hwnd=top_hwnd,
                            pid=pid,
                            win_key=win_key,
                            value=value,
                            skip_web_area=skip_web_area,
                            _retried_stale=True,
                        )
                        return
                raise RuntimeError("Error: target window element is stale or unavailable") from exc
            raise

    def click_at_occluded_point(
        self,
        cx: int,
        cy: int,
        *,
        top_hwnd: int,
        pid: int,
        win_key: str,
        nodes: list[NodeRecord],
        elements: list[Any],
        skip_web_area: bool = False,
    ) -> NodeRecord | None:
        """Click (cx, cy) strictly inside ``top_hwnd`` via cached UIA nodes or scoped Win32 child HWND."""
        matches: list[tuple[int, NodeRecord, Any]] = []
        for idx, n in enumerate(nodes):
            if idx >= len(elements):
                break
            if n.w > 0 and n.h > 0 and n.x <= cx <= (n.x + n.w) and n.y <= cy <= (n.y + n.h):
                area = n.w * n.h
                matches.append((area, n, elements[idx]))

        matches.sort(key=lambda item: item[0])
        for _area, node, el in matches:
            if node.role in ("pane", "custom", "group", "window", "dialog"):
                continue
            self.perform_element_action(
                "click",
                el,
                node,
                top_hwnd=top_hwnd,
                pid=pid,
                win_key=win_key,
                skip_web_area=skip_web_area,
            )
            return node

        child_hwnd = self.win32.find_child_hwnd_at_point(top_hwnd, cx, cy)
        if child_hwnd and self.win32.win32_control_click(child_hwnd, top_hwnd):
            return None

        raise UnsupportedBackgroundControlError(
            f"No interactive UIA control or whitelisted Win32 control at ({cx},{cy}) inside target hwnd={top_hwnd}; "
            "background mode refuses foreground click fallback."
        )

    def perform_scroll(
        self,
        *,
        top_hwnd: int,
        nodes: list[NodeRecord],
        elements: list[Any],
        dx: int,
        dy: int,
        x: int | None,
        y: int | None,
    ) -> None:
        # Classic UIA Scroll providers can call SetFocus. Address the known
        # child control directly with scroll messages instead of invoking them.
        for node in nodes:
            if not node.child_hwnd or node.child_hwnd == top_hwnd:
                continue
            cls_name = self.win32.get_class_name(node.child_hwnd).lower()
            if cls_name != "listbox" and cls_name not in _WIN32_EDIT_CLASSES:
                continue
            if x is not None and y is not None and not (
                node.x <= x <= node.x + node.w and node.y <= y <= node.y + node.h
            ):
                continue
            # Edit controls without scrollbars are not a scroll target.
            style = self.win32.get_window_style(node.child_hwnd)
            if dy and not (style & 0x00200000):  # WS_VSCROLL
                continue
            if dx and not (style & 0x00100000):  # WS_HSCROLL
                continue
            for delta, msg in ((dy, _WM_VSCROLL), (dx, _WM_HSCROLL)):
                if delta:
                    amount = (3 if delta < 0 else 2) if abs(delta) >= 300 else (1 if delta < 0 else 0)
                    self.win32.send_message_timeout(node.child_hwnd, msg, amount)
            return

        def _uia_scroll(uia: Any) -> bool:
            _ = uia
            uia_mod = self.com.uia_module
            scroll_iface = getattr(uia_mod, "IUIAutomationScrollPattern", None)
            if scroll_iface is None:
                return False

            # Scroll amounts: LargeDecrement=0, SmallDecrement=1, NoAmount=2, LargeIncrement=3, SmallIncrement=4
            v_amt = 2
            if dy < 0:
                v_amt = 3 if abs(dy) >= 300 else 4
            elif dy > 0:
                v_amt = 0 if abs(dy) >= 300 else 1
            h_amt = 2
            if dx < 0:
                h_amt = 3 if abs(dx) >= 300 else 4
            elif dx > 0:
                h_amt = 0 if abs(dx) >= 300 else 1

            candidates: list[tuple[int, Any]] = []
            for idx, n in enumerate(nodes):
                if idx >= len(elements):
                    break
                if x is not None and y is not None and n.w > 0 and n.h > 0:
                    if n.x <= x <= (n.x + n.w) and n.y <= y <= (n.y + n.h):
                        candidates.append((n.w * n.h, elements[idx]))
            candidates.sort(key=lambda item: item[0])

            for _area, el in candidates:
                pat = self._get_pattern(el, uia_mod.UIA_ScrollPatternId, scroll_iface)
                if pat is not None:
                    pat.Scroll(h_amt, v_amt)
                    return True

            for el in elements:
                pat = self._get_pattern(el, uia_mod.UIA_ScrollPatternId, scroll_iface)
                if pat is not None:
                    pat.Scroll(h_amt, v_amt)
                    return True
            return False

        if self.com.submit(_uia_scroll, timeout=6.0):
            return

        bx, by, bw, bh = get_window_bounds(top_hwnd)
        sx = x if x is not None else (bx + max(100, bw) // 2)
        sy = y if y is not None else (by + max(100, bh) // 2)
        target_hwnd = self.win32.find_child_hwnd_at_point(top_hwnd, sx, sy) or top_hwnd
        self.win32.win32_scroll_hwnd(target_hwnd, sx, sy, dx, dy)

    def perform_key(
        self,
        chord: str,
        *,
        top_hwnd: int,
        pid: int,
        win_key: str,
        nodes: list[NodeRecord],
        elements: list[Any],
        skip_web_area: bool = False,
    ) -> bool:
        lc = chord.strip().lower()
        if lc in ("escape", "esc", "clear"):
            for idx, n in enumerate(nodes):
                if idx >= len(elements):
                    break
                if n.role == "button" and n.label.lower() in ("clear", "all clear", "cancel", "close", "取消"):
                    self.perform_element_action(
                        "click",
                        elements[idx],
                        n,
                        top_hwnd=top_hwnd,
                        pid=pid,
                        win_key=win_key,
                        skip_web_area=skip_web_area,
                    )
                    return True

            def _close_win(uia: Any) -> bool:
                uia_mod = self.com.uia_module
                win_iface = getattr(uia_mod, "IUIAutomationWindowPattern", None)
                if win_iface is None:
                    return False
                try:
                    root_el = uia.ElementFromHandle(int(top_hwnd))
                    pat = self._get_pattern(root_el, uia_mod.UIA_WindowPatternId, win_iface)
                    if pat is not None:
                        pat.Close()
                        return True
                except Exception:
                    pass
                return False

            if self.com.submit(_close_win, timeout=4.0):
                return True

        elif lc in ("enter", "return"):
            for idx, n in enumerate(nodes):
                if idx >= len(elements):
                    break
                if n.role == "button" and n.label.lower() in ("ok", "submit", "confirm", "yes", "确定"):
                    self.perform_element_action(
                        "click",
                        elements[idx],
                        n,
                        top_hwnd=top_hwnd,
                        pid=pid,
                        win_key=win_key,
                        skip_web_area=skip_web_area,
                    )
                    return True

        raise UnsupportedBackgroundControlError(
            f"Background key chord '{chord}' has no UIA background equivalent on Windows; "
            "foreground keyboard injection is forbidden."
        )

    def perform_menu(
        self,
        path: list[str],
        *,
        top_hwnd: int,
        pid: int,
        win_key: str,
        nodes: list[NodeRecord],
        elements: list[Any],
    ) -> None:
        if self.win32.win32_menu_invoke(top_hwnd, path):
            return

        def _uia_menu(uia: Any) -> bool:
            uia_mod = self.com.uia_module
            ec_iface = getattr(uia_mod, "IUIAutomationExpandCollapsePattern", None)
            inv_iface = getattr(uia_mod, "IUIAutomationInvokePattern", None)
            root_el = uia.ElementFromHandle(int(top_hwnd))
            walker = uia.ControlViewWalker

            # Locate MenuBar
            menu_bar = None
            child = walker.GetFirstChildElement(root_el)
            while child is not None:
                if int(child.CurrentControlType or 0) == UIA_MenuBarControlTypeId:
                    menu_bar = child
                    break
                child = walker.GetNextSiblingElement(child)

            if menu_bar is None:
                return False

            cur_container = menu_bar
            for depth, seg in enumerate(path):
                seg_low = seg.strip().lower()
                c = walker.GetFirstChildElement(cur_container)
                matched = None
                while c is not None:
                    nm = clean_text(c.CurrentName).replace("&", "").lower()
                    if nm == seg_low or (seg_low and seg_low in nm):
                        matched = c
                        break
                    c = walker.GetNextSiblingElement(c)
                if matched is None:
                    return False
                if depth == len(path) - 1:
                    if inv_iface is not None:
                        pat = self._get_pattern(matched, uia_mod.UIA_InvokePatternId, inv_iface)
                        if pat is not None:
                            pat.Invoke()
                            return True
                    return False
                if ec_iface is not None:
                    ec = self._get_pattern(matched, uia_mod.UIA_ExpandCollapsePatternId, ec_iface)
                    if ec is not None:
                        ec.Expand()
                cur_container = matched
            return False

        if self.com.submit(_uia_menu, timeout=6.0):
            return
        raise UnsupportedBackgroundControlError(
            f"Menu path {path!r} could not be invoked via Win32 GetMenu/WM_COMMAND or UIA MenuBar."
        )

    def perform_window_ocr(
        self,
        hwnd: int,
        pid: int,
        win_key: str,
        fallback_nodes: list[NodeRecord],
    ) -> list[str]:
        from fmu.platform.windows.ocr import WindowsOcrBackend

        wx, wy, _ww, _wh = get_window_bounds(hwnd)
        fd, tmp_name = tempfile.mkstemp(prefix="fmu-win-ocr-", suffix=".png")
        os.close(fd)
        tmp_path = Path(tmp_name)
        ocr_lines: list[str] = []
        ocr_records: list[NodeRecord] = []
        try:
            capture_window_png(hwnd, str(tmp_path), pid=pid)
            items = WindowsOcrBackend().recognize_image(str(tmp_path))
            for idx, item in enumerate(items, 1):
                text = clean_text(item.get("label", ""))
                if not text:
                    continue
                rw = max(1, int(round(float(item.get("w", 1)))))
                rh = max(1, int(round(float(item.get("h", 1)))))
                cx = wx + int(round(float(item.get("x", 0))))
                cy = wy + int(round(float(item.get("y", 0))))
                uid = f"@o{idx}"
                ocr_records.append(
                    NodeRecord(
                        uid=uid,
                        struct_key=f"{win_key}|ocr|{text}#{idx}",
                        role="ocr",
                        label=text,
                        value="",
                        enabled=True,
                        x=cx - rw // 2,
                        y=cy - rh // 2,
                        w=rw,
                        h=rh,
                    )
                )
                ocr_lines.append(f'@ocr text "{text}" ({cx},{cy}) [{uid}]')
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

        with self.state.lock:
            self.state.last_reported_win_origin[win_key] = (wx, wy)
            self.state.latest_ocr_records[win_key] = ocr_records

        if not ocr_lines and fallback_nodes:
            for n in fallback_nodes[:60]:
                text = n.label or n.value
                if text and n.w > 0 and n.h > 0:
                    cx = n.x + n.w // 2
                    cy = n.y + n.h // 2
                    ocr_lines.append(f'@ocr text "{text}" ({cx},{cy})')

        return [f"[ocr: {len(ocr_lines)} text blocks]"] + ocr_lines

    def shutdown(self) -> None:
        self.com.shutdown()
