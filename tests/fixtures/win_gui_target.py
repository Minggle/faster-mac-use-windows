#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Standalone pure-Win32 GUI target app for real Windows UIA/Win32 E2E testing."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import queue
import re
import socket
import sys
import threading
from typing import Any

_GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?$")

_IDC_STATUS = 100
_IDC_SUBMIT = 101
_IDC_INPUT_LABEL = 102
_IDC_INPUT_EDIT = 103
_IDC_FEATURE_CHECK = 104
_IDC_OPTIONS_LABEL = 105
_IDC_OPTIONS_LIST = 106
_IDC_OPEN_SECONDARY = 107
_IDC_CUSTOM_CANVAS = 108

_IDC_SEC_LABEL = 200
_IDC_SEC_OK = 201


def _parse_geometry(raw: str) -> tuple[int, int, int, int]:
    m = _GEOMETRY_RE.match((raw or "").strip())
    if not m:
        return (480, 360, 80, 80)
    w = max(200, int(m.group(1)))
    h = max(160, int(m.group(2)))
    x = int(m.group(3)) if m.group(3) is not None else 80
    y = int(m.group(4)) if m.group(4) is not None else 80
    return (w, h, x, y)


class TargetGuiApp:
    """Native Win32 CreateWindowExW target fixture with real UIA controls and one non-UIA canvas."""

    def __init__(self, args: argparse.Namespace) -> None:
        if sys.platform != "win32":
            raise RuntimeError("win_gui_target.py requires Windows (sys.platform == 'win32')")

        from ctypes import wintypes

        self.args = args
        self.pid = os.getpid()
        self.title = str(args.title)
        self.submit_count = 0
        self.custom_canvas_clicks = 0
        self._stop_flag = False
        self._cmd_queue: queue.Queue[tuple[dict[str, Any], threading.Event, dict[str, Any]]] = queue.Queue()
        self._state_sock: socket.socket | None = None
        self.state_port: int | None = None
        self._wndproc_refs: list[Any] = []
        self._final_state: dict[str, Any] | None = None

        self.main_hwnd = 0
        self.secondary_hwnd = 0
        self.status_hwnd = 0
        self.submit_hwnd = 0
        self.edit_hwnd = 0
        self.check_hwnd = 0
        self.list_hwnd = 0
        self.canvas_hwnd = 0
        self.hwnd = 0

        LRESULT = ctypes.c_ssize_t
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class _PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.UpdateWindow.argtypes = [wintypes.HWND]
        user32.UpdateWindow.restype = wintypes.BOOL
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        user32.SetWindowTextW.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        user32.SendMessageW.restype = LRESULT
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetClientRect.restype = wintypes.BOOL
        user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        user32.BeginPaint.restype = wintypes.HDC
        user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        user32.EndPaint.restype = wintypes.BOOL
        user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
        user32.DrawTextW.restype = ctypes.c_int

        gdi32.GetStockObject.argtypes = [ctypes.c_int]
        gdi32.GetStockObject.restype = wintypes.HGDIOBJ
        gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
        gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
        gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
        gdi32.CreatePen.restype = wintypes.HPEN
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        gdi32.Rectangle.restype = wintypes.BOOL
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        gdi32.SetTextColor.restype = wintypes.COLORREF
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPCWSTR,
        ]
        gdi32.CreateFontW.restype = wintypes.HFONT

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._user32 = user32
        self._gdi32 = gdi32
        self._LPARAM = LPARAM
        self._PAINTSTRUCT = _PAINTSTRUCT

        self._WM_DESTROY = 0x0002
        self._WM_PAINT = 0x000F
        self._WM_CLOSE = 0x0010
        self._WM_SETFONT = 0x0030
        self._WM_COMMAND = 0x0111
        self._WM_LBUTTONDOWN = 0x0201
        self._WM_APP_CMD = 0x8001

        self._SW_SHOWNOACTIVATE = 4
        self._SW_SHOWMINNOACTIVE = 7
        self._BM_GETCHECK = 0x00F0
        self._BN_CLICKED = 0
        self._LB_ADDSTRING = 0x0180
        self._LB_GETCURSEL = 0x0188
        self._LB_GETTEXT = 0x0189
        self._LB_GETTEXTLEN = 0x018A

        WS_OVERLAPPEDWINDOW = 0x00CF0000
        WS_CHILD = 0x40000000
        WS_VISIBLE = 0x10000000
        WS_BORDER = 0x00800000
        WS_VSCROLL = 0x00200000
        WS_TABSTOP = 0x00010000
        BS_PUSHBUTTON = 0x00000000
        BS_AUTOCHECKBOX = 0x00000003
        ES_AUTOHSCROLL = 0x0080
        LBS_NOTIFY = 0x0001
        COLOR_BTNFACE_BRUSH = ctypes.cast(ctypes.c_void_p(16), wintypes.HBRUSH)

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self._hinst = kernel32.GetModuleHandleW(None)
        # Use a readable TrueType font rather than the legacy bitmap stock font:
        # Windows OCR cannot reliably read its thin glyphs on Server runners.
        self._gui_font = gdi32.CreateFontW(
            -16, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI"
        )
        self._canvas_font = gdi32.CreateFontW(
            -15, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI"
        )

        self._main_class = f"FMUTargetAppClass_{self.pid}"
        self._sec_class = f"FMUTargetSecondaryClass_{self.pid}"
        self._canvas_class = "FMUCustomCanvas"

        @WNDPROC
        def _main_wndproc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            if msg == self._WM_APP_CMD:
                self._drain_commands()
                return 0
            if msg == self._WM_COMMAND:
                ctrl_id = int(wparam) & 0xFFFF
                notif = (int(wparam) >> 16) & 0xFFFF
                if notif == self._BN_CLICKED:
                    if ctrl_id == _IDC_SUBMIT:
                        self._on_submit()
                        return 0
                    if ctrl_id == _IDC_OPEN_SECONDARY:
                        self._open_secondary()
                        return 0
            elif msg == self._WM_CLOSE:
                self._capture_final_state()
                self._stop_flag = True
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == self._WM_DESTROY:
                self._capture_final_state()
                self._stop_flag = True
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        @WNDPROC
        def _sec_wndproc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            if msg == self._WM_COMMAND:
                ctrl_id = int(wparam) & 0xFFFF
                notif = (int(wparam) >> 16) & 0xFFFF
                if ctrl_id == _IDC_SEC_OK and notif == self._BN_CLICKED:
                    user32.DestroyWindow(hwnd)
                    return 0
            elif msg == self._WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == self._WM_DESTROY:
                if int(hwnd or 0) == int(self.secondary_hwnd):
                    self.secondary_hwnd = 0
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        @WNDPROC
        def _canvas_wndproc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            if msg == self._WM_LBUTTONDOWN:
                self.custom_canvas_clicks += 1
                return 0
            if msg == self._WM_PAINT:
                ps = _PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                try:
                    rc = wintypes.RECT()
                    user32.GetClientRect(hwnd, ctypes.byref(rc))
                    bg_brush = gdi32.CreateSolidBrush(0x002A170F)  # #0f172a
                    border_pen = gdi32.CreatePen(0, 2, 0x00F8BD38)  # #38bdf8
                    old_brush = gdi32.SelectObject(hdc, bg_brush)
                    old_pen = gdi32.SelectObject(hdc, border_pen)
                    gdi32.Rectangle(hdc, rc.left, rc.top, rc.right, rc.bottom)
                    gdi32.SelectObject(hdc, old_pen)
                    gdi32.SelectObject(hdc, old_brush)
                    gdi32.DeleteObject(border_pen)
                    gdi32.DeleteObject(bg_brush)

                    old_font = None
                    if self._canvas_font:
                        old_font = gdi32.SelectObject(hdc, self._canvas_font)
                    gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
                    gdi32.SetTextColor(hdc, 0x00FCFAF8)  # #f8fafc
                    user32.DrawTextW(
                        hdc,
                        "Custom Unexposed Canvas",
                        -1,
                        ctypes.byref(rc),
                        0x01 | 0x04 | 0x20,  # DT_CENTER | DT_VCENTER | DT_SINGLELINE
                    )
                    if old_font:
                        gdi32.SelectObject(hdc, old_font)
                finally:
                    user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        for cls_name, proc, bg_brush in (
            (self._main_class, _main_wndproc, COLOR_BTNFACE_BRUSH),
            (self._sec_class, _sec_wndproc, COLOR_BTNFACE_BRUSH),
            (self._canvas_class, _canvas_wndproc, None),
        ):
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.style = 0x0003  # CS_HREDRAW | CS_VREDRAW
            wc.lpfnWndProc = proc
            wc.hInstance = self._hinst
            wc.hbrBackground = bg_brush
            wc.lpszClassName = cls_name
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                raise OSError(ctypes.get_last_error(), f"RegisterClassExW({cls_name}) failed")
            self._wndproc_refs.extend((proc, wc))

        win_w, win_h, win_x, win_y = _parse_geometry(args.geometry)
        self.main_hwnd = int(
            user32.CreateWindowExW(
                0,
                self._main_class,
                self.title,
                WS_OVERLAPPEDWINDOW,
                win_x,
                win_y,
                win_w,
                win_h,
                None,
                None,
                self._hinst,
                None,
            )
            or 0
        )
        if not self.main_hwnd:
            raise OSError(ctypes.get_last_error(), "CreateWindowExW main window failed")
        self.hwnd = self.main_hwnd

        def _make_child(
            cls_name: str,
            text: str,
            style: int,
            x: int,
            y: int,
            w: int,
            h: int,
            ctrl_id: int,
        ) -> int:
            ch = int(
                user32.CreateWindowExW(
                    0,
                    cls_name,
                    text,
                    WS_CHILD | WS_VISIBLE | style,
                    x,
                    y,
                    w,
                    h,
                    wintypes.HWND(self.main_hwnd),
                    ctypes.c_void_p(ctrl_id),
                    self._hinst,
                    None,
                )
                or 0
            )
            if not ch:
                raise OSError(ctypes.get_last_error(), f"CreateWindowExW({cls_name}, id={ctrl_id}) failed")
            if self._gui_font:
                user32.SendMessageW(wintypes.HWND(ch), self._WM_SETFONT, self._gui_font, 1)
            return ch

        # Exact creation order ensures UIA preceding_static label association for EDIT and LISTBOX
        self.status_hwnd = _make_child("STATIC", "Status: idle", 0, 14, 10, 430, 22, _IDC_STATUS)
        self.submit_hwnd = _make_child(
            "BUTTON", "Submit Action", WS_TABSTOP | BS_PUSHBUTTON, 14, 38, 145, 28, _IDC_SUBMIT
        )
        _make_child("STATIC", "Target Input", 0, 14, 76, 95, 22, _IDC_INPUT_LABEL)
        self.edit_hwnd = _make_child(
            "EDIT", "", WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL, 114, 73, 325, 26, _IDC_INPUT_EDIT
        )
        self.check_hwnd = _make_child(
            "BUTTON", "Enable Feature", WS_TABSTOP | BS_AUTOCHECKBOX, 14, 107, 165, 24, _IDC_FEATURE_CHECK
        )
        _make_child("STATIC", "Target Options", 0, 14, 136, 140, 20, _IDC_OPTIONS_LABEL)
        self.list_hwnd = _make_child(
            "LISTBOX",
            "",
            LBS_NOTIFY | WS_BORDER | WS_VSCROLL | WS_TABSTOP,
            14,
            158,
            425,
            64,
            _IDC_OPTIONS_LIST,
        )
        for item in ("Alpha", "Beta", "Gamma"):
            buf = ctypes.create_unicode_buffer(item)
            addr = ctypes.cast(buf, ctypes.c_void_p).value or 0
            user32.SendMessageW(wintypes.HWND(self.list_hwnd), self._LB_ADDSTRING, 0, LPARAM(addr))

        _make_child(
            "BUTTON", "Open Secondary", WS_TABSTOP | BS_PUSHBUTTON, 14, 228, 145, 28, _IDC_OPEN_SECONDARY
        )
        self.canvas_hwnd = _make_child(self._canvas_class, "", 0, 14, 262, 240, 42, _IDC_CUSTOM_CANVAS)

        show_cmd = self._SW_SHOWMINNOACTIVE if args.minimized else self._SW_SHOWNOACTIVATE
        user32.ShowWindow(wintypes.HWND(self.main_hwnd), show_cmd)
        user32.UpdateWindow(wintypes.HWND(self.main_hwnd))

        if args.multi_window:
            self._open_secondary()

        if args.state_port is not None:
            self._start_state_server(args.state_port)
        self._start_stdin_reader()

    def _get_win_text(self, hwnd: int) -> str:
        if not hwnd or not self._user32.IsWindow(self._wintypes.HWND(hwnd)):
            return ""
        n = int(self._user32.GetWindowTextLengthW(self._wintypes.HWND(hwnd)))
        cap = max(256, n + 2)
        buf = self._ctypes.create_unicode_buffer(cap)
        copied = int(self._user32.GetWindowTextW(self._wintypes.HWND(hwnd), buf, cap))
        return buf.value[:copied] if copied > 0 else ""

    def _on_submit(self) -> None:
        self.submit_count += 1
        self._user32.SetWindowTextW(
            self._wintypes.HWND(self.status_hwnd),
            f"Status: clicked {self.submit_count}",
        )

    def _open_secondary(self) -> None:
        if self.secondary_hwnd and self._user32.IsWindow(self._wintypes.HWND(self.secondary_hwnd)):
            return
        WS_OVERLAPPEDWINDOW = 0x00CF0000
        WS_CHILD = 0x40000000
        WS_VISIBLE = 0x10000000
        WS_TABSTOP = 0x00010000
        sec = int(
            self._user32.CreateWindowExW(
                0,
                self._sec_class,
                "FMU E2E Secondary Window",
                WS_OVERLAPPEDWINDOW,
                140,
                140,
                320,
                220,
                self._wintypes.HWND(self.main_hwnd),
                None,
                self._hinst,
                None,
            )
            or 0
        )
        if not sec:
            return
        self.secondary_hwnd = sec
        lbl = int(
            self._user32.CreateWindowExW(
                0,
                "STATIC",
                "Secondary Window Active",
                WS_CHILD | WS_VISIBLE,
                16,
                20,
                260,
                24,
                self._wintypes.HWND(sec),
                self._ctypes.c_void_p(_IDC_SEC_LABEL),
                self._hinst,
                None,
            )
            or 0
        )
        ok_btn = int(
            self._user32.CreateWindowExW(
                0,
                "BUTTON",
                "Secondary OK",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP,
                16,
                60,
                130,
                30,
                self._wintypes.HWND(sec),
                self._ctypes.c_void_p(_IDC_SEC_OK),
                self._hinst,
                None,
            )
            or 0
        )
        for ch in (lbl, ok_btn):
            if ch and self._gui_font:
                self._user32.SendMessageW(self._wintypes.HWND(ch), self._WM_SETFONT, self._gui_font, 1)
        self._user32.ShowWindow(self._wintypes.HWND(sec), self._SW_SHOWNOACTIVATE)
        self._user32.UpdateWindow(self._wintypes.HWND(sec))

    def collect_state(self) -> dict[str, Any]:
        selected_items: list[str] = []
        if self.list_hwnd and self._user32.IsWindow(self._wintypes.HWND(self.list_hwnd)):
            raw_idx = int(self._user32.SendMessageW(self._wintypes.HWND(self.list_hwnd), self._LB_GETCURSEL, 0, 0))
            if raw_idx >= 0:
                tlen = int(
                    self._user32.SendMessageW(
                        self._wintypes.HWND(self.list_hwnd), self._LB_GETTEXTLEN, raw_idx, 0
                    )
                )
                if tlen >= 0:
                    buf = self._ctypes.create_unicode_buffer(max(64, tlen + 2))
                    addr = self._ctypes.cast(buf, self._ctypes.c_void_p).value or 0
                    copied = int(
                        self._user32.SendMessageW(
                            self._wintypes.HWND(self.list_hwnd),
                            self._LB_GETTEXT,
                            raw_idx,
                            self._LPARAM(addr),
                        )
                    )
                    if copied > 0:
                        selected_items.append(buf.value[:copied])

        checked = False
        if self.check_hwnd and self._user32.IsWindow(self._wintypes.HWND(self.check_hwnd)):
            checked = (
                int(self._user32.SendMessageW(self._wintypes.HWND(self.check_hwnd), self._BM_GETCHECK, 0, 0))
                == 1
            )

        secondary_open = bool(
            self.secondary_hwnd and self._user32.IsWindow(self._wintypes.HWND(self.secondary_hwnd))
        )
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "title": self.title,
            "submit_count": self.submit_count,
            "status_text": self._get_win_text(self.status_hwnd),
            "entry_text": self._get_win_text(self.edit_hwnd),
            "feature_enabled": checked,
            "selected_items": selected_items,
            "secondary_open": secondary_open,
            "custom_canvas_clicks": self.custom_canvas_clicks,
        }

    def _capture_final_state(self) -> None:
        try:
            if self.main_hwnd and self._user32.IsWindow(self._wintypes.HWND(self.main_hwnd)):
                self._final_state = self.collect_state()
        except Exception:
            pass

    def _handle_command(self, req: dict[str, Any]) -> dict[str, Any]:
        ev = threading.Event()
        box: dict[str, Any] = {}
        self._cmd_queue.put((req, ev, box))
        if self.main_hwnd:
            self._user32.PostMessageW(self._wintypes.HWND(self.main_hwnd), self._WM_APP_CMD, 0, 0)
        ev.wait(timeout=3.0)
        return box

    def _drain_commands(self) -> None:
        while not self._cmd_queue.empty():
            req, ev, box = self._cmd_queue.get_nowait()
            cmd = str(req.get("cmd") or "get_state")
            try:
                if cmd == "ping":
                    box["result"] = {"ok": True}
                elif cmd == "get_state":
                    box["result"] = self.collect_state()
                elif cmd == "quit":
                    state = self.collect_state()
                    self._final_state = state
                    box["result"] = state
                    self._stop_flag = True
                    self._user32.PostMessageW(self._wintypes.HWND(self.main_hwnd), self._WM_CLOSE, 0, 0)
                else:
                    box["error"] = f"unknown command: {cmd}"
            except Exception as exc:
                box["error"] = str(exc)
            finally:
                ev.set()

    def _start_stdin_reader(self) -> None:
        def _reader() -> None:
            while not self._stop_flag:
                try:
                    line = sys.stdin.readline()
                except Exception:
                    break
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict):
                        req = {"cmd": "get_state"}
                except ValueError:
                    req = {"cmd": "get_state"}
                resp = self._handle_command(req)
                sys.stdout.write("CMD_RESP " + json.dumps(resp) + "\n")
                sys.stdout.flush()
                if req.get("cmd") == "quit":
                    break

        threading.Thread(target=_reader, daemon=True).start()

    def _start_state_server(self, port: int) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(8)
        self._state_sock = srv
        self.state_port = int(srv.getsockname()[1])

        def _serve() -> None:
            while not self._stop_flag:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    break
                try:
                    data = conn.recv(4096).decode("utf-8", errors="replace").strip()
                    req = json.loads(data) if data else {"cmd": "get_state"}
                    if not isinstance(req, dict):
                        req = {"cmd": "get_state"}
                    resp = self._handle_command(req)
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                except Exception as exc:
                    try:
                        conn.sendall((json.dumps({"error": str(exc)}) + "\n").encode("utf-8"))
                    except OSError:
                        pass
                finally:
                    conn.close()

        threading.Thread(target=_serve, daemon=True).start()

    def run(self) -> None:
        ready_parts = [f"READY hwnd={self.hwnd} pid={self.pid}"]
        if self.state_port is not None:
            ready_parts.append(f"state_port={self.state_port}")
        ready_line = " ".join(ready_parts)
        if self.args.ready_file:
            Path(self.args.ready_file).write_text(ready_line + "\n", encoding="utf-8")
        sys.stdout.write(ready_line + "\n")
        sys.stdout.flush()
        try:
            msg = self._wintypes.MSG()
            while self._user32.GetMessageW(self._ctypes.byref(msg), None, 0, 0) > 0:
                self._user32.TranslateMessage(self._ctypes.byref(msg))
                self._user32.DispatchMessageW(self._ctypes.byref(msg))
        finally:
            self._stop_flag = True
            if self._state_sock is not None:
                try:
                    self._state_sock.close()
                except OSError:
                    pass
            try:
                state = self._final_state if self._final_state is not None else self.collect_state()
                sys.stdout.write("TARGET_STATE " + json.dumps(state) + "\n")
                sys.stdout.flush()
            except Exception:
                pass
            for font in (self._canvas_font, self._gui_font):
                if font:
                    try:
                        self._gdi32.DeleteObject(font)
                    except Exception:
                        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="FMU E2E Windows GUI Target Fixture")
    parser.add_argument("--title", default="FMU E2E Target App")
    parser.add_argument("--geometry", default="480x360+80+80")
    parser.add_argument("--minimized", action="store_true")
    parser.add_argument("--multi-window", action="store_true")
    parser.add_argument("--state-port", type=int, default=None)
    parser.add_argument("--ready-file", default=None)
    args = parser.parse_args()
    app = TargetGuiApp(args)
    app.run()


if __name__ == "__main__":
    main()
