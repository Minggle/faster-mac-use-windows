#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Real Windows OS 4-tier opaque-box E2E test suite (zero mocks, zero skips).

Imports cleanly on any Python 3.10+ platform (including macOS/Linux for pytest
collection) and executes real Win32 / UIA / PrintWindow / Media OCR / Chromium
MV3 & Edge-Chrome CDP tests on Windows.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time
from typing import Any
import unittest
import zlib
import uuid

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
TESTS_DIR = ROOT / "tests"
BENCHMARKS_DIR = ROOT / "benchmarks"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARKS_DIR))

from e2e_harness import (  # noqa: E402
    E2EEnv,
    E2EFixtureServer,
    RealCdpBrowser,
    RealExtensionBrowser,
    Win32Inspect,
    WinGuiPair,
    get_unsupported_error_type,
    run_cli,
    runtime_session,
    tier_marker,
)


def setUpModule() -> None:
    if os.environ.get("FMU_INTERACTIVE_TEST_DESKTOP") != "1":
        raise RuntimeError(
            "Native acceptance tests take focus and move the cursor during fixture setup. "
            "Run only on a dedicated test desktop with FMU_INTERACTIVE_TEST_DESKTOP=1; "
            "do not run on a desktop in active use."
        )


def _guard_cls() -> type[Any]:
    from guard import BackgroundIntrusionGuard

    return BackgroundIntrusionGuard


def _parse_png_info(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError(f"Invalid PNG signature in {path} (len={len(data)})")
    if data[12:16] != b"IHDR":
        raise AssertionError(f"Missing PNG IHDR chunk in {path}")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _write_blank_png(path: Path, width: int = 64, height: int = 64) -> None:
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + (b"\xff\xff\xff" * width) for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw_rows))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def _show_window_minimized(hwnd: int) -> None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow.restype = ctypes.c_bool
    sw_minimize = 6
    user32.ShowWindow(ctypes.c_void_p(int(hwnd)), sw_minimize)


def _poll_until(predicate: Any, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _extract_uid_for_line(snapshot: str, *needles: str) -> str:
    for line in snapshot.splitlines():
        stripped = line.strip()
        if not stripped.startswith("@"):
            continue
        low = stripped.lower()
        if all(n.lower() in low for n in needles):
            return stripped.split()[0]
    return ""


def _extract_ocr_uid(ocr_out: str, needle: str) -> str:
    low_needle = needle.lower()
    for line in ocr_out.splitlines():
        if low_needle not in line.lower():
            continue
        m_bracket = re.search(r"\[(@o(?:cr)?\d+)\]", line)
        if m_bracket:
            return m_bracket.group(1)
        m_lead = re.match(r"^\s*(@o(?:cr)?\d+)\b", line)
        if m_lead:
            return m_lead.group(1)
    return ""


def _spawn_win32_standard_controls_app(title: str = "FMU Win32 Controls Target") -> tuple[subprocess.Popen[str], int, int, int]:
    """Spawn a real Win32 CreateWindowExW window with BUTTON + EDIT child controls."""
    win32_script = r"""
import ctypes
from ctypes import wintypes
import json
import os
import socket
import sys
import threading

title = sys.argv[1]
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

class WNDCLASSEXW(ctypes.Structure):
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

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = ctypes.c_bool
user32.UpdateWindow.argtypes = [wintypes.HWND]
user32.UpdateWindow.restype = ctypes.c_bool
user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
user32.SetWindowTextW.restype = ctypes.c_bool
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = ctypes.c_bool
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = ctypes.c_bool
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
BN_CLICKED = 0
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_BORDER = 0x00800000
WS_TABSTOP = 0x00010000
ES_AUTOHSCROLL = 0x0080
BS_PUSHBUTTON = 0x00000000

state = {"clicks": 0, "edit_hwnd": None, "static_hwnd": None, "main_hwnd": None}

@WNDPROC
def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_COMMAND:
        ctl_id = wparam & 0xFFFF
        notif = (wparam >> 16) & 0xFFFF
        if ctl_id == 102 and notif == BN_CLICKED:
            state["clicks"] += 1
            if state["static_hwnd"]:
                user32.SetWindowTextW(state["static_hwnd"], f"Win32 Status: clicked {state['clicks']}")
            return 0
    elif msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
hinst = kernel32.GetModuleHandleW(None)
cls_name = f"FMUWin32TargetClass_{os.getpid()}"
wc = WNDCLASSEXW()
wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
wc.lpfnWndProc = wndproc
wc.hInstance = hinst
wc.hbrBackground = gdi32.GetStockObject(0)
wc.lpszClassName = cls_name
if not user32.RegisterClassExW(ctypes.byref(wc)):
    raise OSError(ctypes.get_last_error(), "RegisterClassExW failed")

main_hwnd = user32.CreateWindowExW(
    0, cls_name, title, WS_OVERLAPPEDWINDOW,
    90, 90, 440, 260, None, None, hinst, None
)
state["main_hwnd"] = main_hwnd
state["static_hwnd"] = user32.CreateWindowExW(
    0, "STATIC", "Win32 Status: idle", WS_CHILD | WS_VISIBLE,
    20, 20, 380, 24, main_hwnd, ctypes.c_void_p(100), hinst, None
)
state["edit_hwnd"] = user32.CreateWindowExW(
    0, "EDIT", "", WS_CHILD | WS_VISIBLE | WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL,
    20, 60, 360, 28, main_hwnd, ctypes.c_void_p(101), hinst, None
)
user32.CreateWindowExW(
    0, "BUTTON", "Win32 Push Button", WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
    20, 108, 180, 32, main_hwnd, ctypes.c_void_p(102), hinst, None
)
user32.ShowWindow(main_hwnd, 4)  # SW_SHOWNOACTIVATE
user32.UpdateWindow(main_hwnd)

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("127.0.0.1", 0))
srv.listen(8)
port = int(srv.getsockname()[1])

def _read_txt(h):
    buf = ctypes.create_unicode_buffer(512)
    n = user32.GetWindowTextW(h, buf, 512)
    return buf.value[:n] if n > 0 else ""

def _serve():
    while True:
        try:
            conn, _ = srv.accept()
        except OSError:
            break
        try:
            raw = conn.recv(4096).decode("utf-8", errors="replace").strip()
            req = json.loads(raw) if raw else {"cmd": "get_state"}
            cmd = req.get("cmd")
            res = {
                "clicks": state["clicks"],
                "edit_text": _read_txt(state["edit_hwnd"]),
                "status_text": _read_txt(state["static_hwnd"]),
            }
            conn.sendall((json.dumps({"result": res}) + "\n").encode("utf-8"))
            if cmd == "quit":
                user32.PostMessageW(main_hwnd, WM_CLOSE, 0, 0)
                break
        finally:
            conn.close()

threading.Thread(target=_serve, daemon=True).start()
sys.stdout.write(f"READY hwnd={int(main_hwnd)} pid={os.getpid()} state_port={port}\n")
sys.stdout.flush()

msg = wintypes.MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", win32_script, title],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    hwnd, pid, state_port = WinGuiPair._wait_ready(proc, "win32_controls_app", 15.0)
    assert state_port is not None
    return proc, hwnd, pid, state_port


def _spawn_disabled_button_app(title: str = "FMU Disabled Control Target") -> tuple[subprocess.Popen[str], int, int, int]:
    """Spawn a pure Win32 window containing an explicitly disabled WS_DISABLED Button."""
    script = r"""
import ctypes
from ctypes import wintypes
import json, os, socket, sys, threading

title = sys.argv[1]
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

class WNDCLASSEXW(ctypes.Structure):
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

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = ctypes.c_bool
user32.UpdateWindow.argtypes = [wintypes.HWND]
user32.UpdateWindow.restype = ctypes.c_bool
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = ctypes.c_bool
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = ctypes.c_bool
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
BN_CLICKED = 0
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_DISABLED = 0x08000000
BS_PUSHBUTTON = 0x00000000

clicks = {"n": 0}

@WNDPROC
def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_COMMAND:
        if (wparam & 0xFFFF) == 101 and ((wparam >> 16) & 0xFFFF) == BN_CLICKED:
            clicks["n"] += 1
            return 0
    elif msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
hinst = kernel32.GetModuleHandleW(None)
cls_name = f"FMUDisabledBtnClass_{os.getpid()}"
wc = WNDCLASSEXW()
wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
wc.lpfnWndProc = wndproc
wc.hInstance = hinst
wc.hbrBackground = ctypes.cast(ctypes.c_void_p(16), wintypes.HBRUSH)
wc.lpszClassName = cls_name
if not user32.RegisterClassExW(ctypes.byref(wc)):
    raise OSError(ctypes.get_last_error(), "RegisterClassExW failed")

hwnd = user32.CreateWindowExW(
    0, cls_name, title, WS_OVERLAPPEDWINDOW,
    100, 100, 360, 200, None, None, hinst, None
)
user32.CreateWindowExW(
    0, "BUTTON", "Disabled Action", WS_CHILD | WS_VISIBLE | WS_DISABLED | BS_PUSHBUTTON,
    24, 32, 180, 36, hwnd, ctypes.c_void_p(101), hinst, None
)
user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
user32.UpdateWindow(hwnd)

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("127.0.0.1", 0))
srv.listen(4)
port = int(srv.getsockname()[1])

def _serve():
    while True:
        try:
            conn, _ = srv.accept()
        except OSError:
            break
        try:
            raw = conn.recv(1024).decode("utf-8", errors="replace").strip()
            req = json.loads(raw) if raw else {}
            conn.sendall((json.dumps({"result": {"clicks": clicks["n"]}}) + "\n").encode("utf-8"))
            if req.get("cmd") == "quit":
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                break
        finally:
            conn.close()

threading.Thread(target=_serve, daemon=True).start()
sys.stdout.write(f"READY hwnd={int(hwnd)} pid={os.getpid()} state_port={port}\n")
sys.stdout.flush()
msg = wintypes.MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", script, title],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    hwnd, pid, state_port = WinGuiPair._wait_ready(proc, "disabled_control_app", 15.0)
    assert state_port is not None
    return proc, hwnd, pid, state_port


def _find_window_for_pid(pid: int, timeout: float = 10.0) -> int:
    """Locate a visible top-level HWND belonging to `pid` on Windows."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    wndenumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_ssize_t)
    user32.EnumWindows.argtypes = [wndenumproc, ctypes.c_ssize_t]
    user32.EnumWindows.restype = ctypes.c_bool
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.IsWindowVisible.restype = ctypes.c_bool

    found_hwnd = 0
    deadline = time.perf_counter() + timeout

    @wndenumproc
    def _cb(hwnd_val: int, _lparam: int) -> bool:
        nonlocal found_hwnd
        if hwnd_val and user32.IsWindowVisible(ctypes.c_void_p(hwnd_val)):
            wpid = Win32Inspect.get_window_pid(int(hwnd_val))
            if wpid == pid and Win32Inspect.get_window_text(int(hwnd_val)):
                found_hwnd = int(hwnd_val)
                return False
        return True

    while time.perf_counter() < deadline:
        found_hwnd = 0
        user32.EnumWindows(_cb, 0)
        if found_hwnd:
            return found_hwnd
        time.sleep(0.1)
    raise TimeoutError(f"No visible titled window appeared for pid={pid} within {timeout}s")


@contextmanager
def _owned_notepad(env: E2EEnv):
    """Find the real modern/classic Notepad by our unique document, not its launcher PID."""
    from fmu.platform.windows.uia_backend import UiaBackend
    backend = UiaBackend()
    before = {win.pid for win in backend.win32.enumerate_windows() if win.exe_stem.lower() == "notepad"}
    document = env.root / f"fmu-notepad-{uuid.uuid4().hex}.txt"
    document.write_text("", encoding="utf-8")
    proc = subprocess.Popen(["notepad.exe", str(document)], creationflags=subprocess.CREATE_NO_WINDOW)
    owned = None
    try:
        deadline = time.perf_counter() + 15
        while time.perf_counter() < deadline:
            matches = [win for win in backend.win32.enumerate_windows()
                       if win.exe_stem.lower() == "notepad" and document.stem in win.title]
            if len(matches) == 1:
                owned = matches[0]
                break
            time.sleep(0.05)
        if owned is None:
            raise TimeoutError(f"Notepad did not expose our test document {document.name}")
        yield owned
    finally:
        # Also discover windows created just before a startup failure.
        matches = [win for win in backend.win32.enumerate_windows()
                   if win.exe_stem.lower() == "notepad" and document.stem in win.title]
        for win in matches:
            backend.win32.send_message_timeout(win.hwnd, 0x0010, 0)  # WM_CLOSE
            # Modern Notepad can hand off to a new process, while the launcher
            # already exited. Terminate only a process created by this fixture,
            # never one that had a user window before the test.
            if win.pid not in before:
                subprocess.run(["taskkill", "/PID", str(win.pid), "/F"], capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=5)
        backend.shutdown()


def _spawn_distraction_only() -> tuple[subprocess.Popen[str], int, int]:
    """Launch standalone foreground distraction window and anchor cursor inside it."""
    proc = WinGuiPair._spawn_gui("win_gui_distraction.py", [])
    state_port = None
    try:
        hwnd, _pid, state_port = WinGuiPair._wait_ready(proc, "win_gui_distraction.py", 15.0)
        assert state_port is not None
        if not Win32Inspect.wait_foreground_window(hwnd, timeout=5.0):
            raise RuntimeError(f"Failed to lock foreground on distraction hwnd={hwnd}")
        left, top, right, bottom = Win32Inspect.get_window_rect(hwnd)
        ax = left + max(60, (right - left) // 2)
        ay = top + max(80, min(140, (bottom - top) // 3))
        if not Win32Inspect.set_cursor_pos(ax, ay):
            raise RuntimeError(f"SetCursorPos({ax}, {ay}) failed")
        return proc, hwnd, state_port
    except BaseException:
        WinGuiPair._shutdown_gui(proc, state_port, "win_gui_distraction.py")
        raise


class TestWindowsE2EE5NativeUIA(unittest.TestCase):
    """E5: Windows Native UIA & Background Control (Tier 1 & Tier 2)."""

    @tier_marker("tier1", "windows")
    def test_e5_t1_01_win_gui_target_enumeration(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), WinGuiPair() as pair, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                snap = rt.execute(
                    {
                        "code": (
                            'let app = await cua.getApp("FMU E2E Target App"); '
                            "return await app.snapshot();"
                        )
                    }
                )
            rep = guard.stop()
            self.assertTrue(rep.focus_monitored, f"Guard not monitored: {rep}")
            self.assertEqual(rep.focus_changes, 0, f"Unexpected focus steal: {rep}")
            self.assertLessEqual(rep.cursor_moved_px, 1.0, f"Unexpected cursor drift: {rep}")
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

            header = snap.splitlines()[0] if snap else ""
            self.assertIn("app=", header)
            self.assertIn(f"pid={pair.target_pid}", header)
            self.assertIn("win=", header)
            self.assertIn("els=", header)
            self.assertRegex(header, r"\bcrc=[0-9a-fA-F]+\b")
            self.assertIn("@a", snap)
            self.assertIn("Submit Action", snap)
            self.assertIn("Enable Feature", snap)
            self.assertIn("Beta", snap)

    @tier_marker("tier1", "windows")
    def test_e5_t1_02_background_uia_actions_occluded(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), WinGuiPair() as pair, runtime_session() as rt:
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                app = rt.cua.getApp("FMU E2E Target App")
                out = app.set("Target Input", "hello-uia").click("Submit Action").diff()
            rep = guard.stop()

            self.assertNotIn("! errors:", out)
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)
            self.assertTrue(rep.focus_monitored)
            self.assertEqual(rep.focus_changes, 0)
            self.assertLessEqual(rep.cursor_moved_px, 1.0)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

            tgt_state = pair.get_target_state()
            self.assertEqual(tgt_state["entry_text"], "hello-uia")
            self.assertGreaterEqual(tgt_state["submit_count"], 1)
            self.assertIn("clicked", tgt_state["status_text"])

            dist_state = pair.get_distraction_state()
            self.assertEqual(dist_state["text"], "KEEP_UNTOUCHED")
            self.assertEqual(dist_state["key_events"], 0)

    @tier_marker("tier1", "windows")
    def test_e5_t1_03_multi_window_toggle_selection_and_scroll(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), WinGuiPair(target_args=["--multi-window"]) as pair, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                sec_snap = rt.execute(
                    {
                        "surface": "app",
                        "app": "FMU E2E Target App",
                        "window": "FMU E2E Secondary Window",
                        "diff": False,
                    }
                )
                self.assertIn("Secondary Window Active", sec_snap)
                self.assertIn("Secondary OK", sec_snap)

                idx1 = rt.execute(
                    {"surface": "app", "app": "FMU E2E Target App", "windowIndex": 1, "diff": False}
                )
                idx2 = rt.execute(
                    {"surface": "app", "app": "FMU E2E Target App", "windowIndex": 2, "diff": False}
                )
                self.assertNotEqual(idx1.splitlines()[0], idx2.splitlines()[0])

                main_app = rt.cua.getApp("FMU E2E Target App", window="FMU E2E Target App")
                action_outputs = []
                for action, label in (
                    (lambda: main_app.click("Enable Feature"), "toggle"),
                    (lambda: main_app.click("Beta"), "select"),
                    (lambda: main_app.scroll(dy=-120), "scroll"),
                ):
                    action_outputs.append(action().diff())
                    self.assertEqual(
                        Win32Inspect.get_foreground_window(), pair.distraction_hwnd,
                        f"Foreground changed after {label}",
                    )
                act_out = "\n".join(action_outputs)
            rep = guard.stop()

            self.assertNotIn("! errors:", act_out)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)

            tgt_state = pair.get_target_state()
            self.assertTrue(tgt_state["feature_enabled"])
            self.assertIn("Beta", tgt_state["selected_items"])

    @tier_marker("tier1", "windows")
    def test_e5_t1_04_unchanged_crc_and_mutated_diffs(self) -> None:
        with E2EEnv(), WinGuiPair() as pair, runtime_session() as rt:
            snap = rt.execute({"surface": "app", "app": "FMU E2E Target App", "diff": False})
            self.assertIn("crc=", snap)

            unchanged = rt.execute({"surface": "app", "app": "FMU E2E Target App", "diff": True})
            self.assertIn("= unchanged (crc=", unchanged)

            mutated = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "click", "name": "Submit Action"}],
                    "diff": True,
                }
            )
            self.assertNotIn("= unchanged", mutated)
            self.assertTrue(
                any(line.startswith(("~ ", "+ ", "- ")) for line in mutated.splitlines()),
                f"Expected compact delta lines in diff output: {mutated}",
            )
            self.assertEqual(pair.get_target_state()["submit_count"], 1)

            unchanged_after = rt.execute({"surface": "app", "app": "FMU E2E Target App", "diff": True})
            self.assertIn("= unchanged (crc=", unchanged_after)

    @tier_marker("tier1", "windows")
    def test_e5_t1_05_safe_background_win32_message_downgrade(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, runtime_session() as rt:
            win32_proc, _win32_hwnd, win32_pid, win32_port = _spawn_win32_standard_controls_app()
            env.track_process(win32_proc)
            dist_proc, dist_hwnd, dist_port = _spawn_distraction_only()
            env.track_process(dist_proc)
            try:
                self.assertEqual(Win32Inspect.get_foreground_window(), dist_hwnd)
                with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                    snap = rt.execute(
                        {"surface": "app", "app": "FMU Win32 Controls Target", "diff": False}
                    )
                    self.assertIn(f"pid={win32_pid}", snap)
                    edit_uid = _extract_uid_for_line(snap, "edit") or _extract_uid_for_line(snap, "textfield")
                    self.assertTrue(edit_uid.startswith("@a"), f"Missing Win32 EDIT UID in: {snap}")

                    out = rt.execute(
                        {
                            "surface": "app",
                            "app": "FMU Win32 Controls Target",
                            "steps": [
                                {"op": "set", "uid": edit_uid, "value": "win32-msg-ok"},
                                {"op": "click", "name": "Win32 Push Button"},
                            ],
                            "diff": True,
                        }
                    )
                rep = guard.stop()

                self.assertNotIn("! errors:", out)
                self.assertTrue(rep.focus_monitored)
                self.assertEqual(rep.focus_changes, 0)
                self.assertLessEqual(rep.cursor_moved_px, 1.0)
                self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")
                fg_hwnd = Win32Inspect.get_foreground_window()
                self.assertEqual(
                    fg_hwnd,
                    dist_hwnd,
                    f"Foreground changed: fg_hwnd={fg_hwnd} "
                    f"(title={Win32Inspect.get_window_text(fg_hwnd)!r}, "
                    f"pid={Win32Inspect.get_window_pid(fg_hwnd)}) != dist_hwnd={dist_hwnd} "
                    f"(win32_hwnd={_win32_hwnd}, win32_pid={win32_pid})",
                )

                w32_state = WinGuiPair._query_ipc(win32_port, win32_proc, "get_state")
                self.assertEqual(w32_state["edit_text"], "win32-msg-ok")
                self.assertGreaterEqual(w32_state["clicks"], 1)
                self.assertIn("clicked", w32_state["status_text"])

                dist_state = WinGuiPair._query_ipc(dist_port, dist_proc, "get_state")
                self.assertEqual(dist_state["text"], "KEEP_UNTOUCHED")
                self.assertEqual(dist_state["key_events"], 0)
            finally:
                WinGuiPair._shutdown_gui(dist_proc, dist_port, "win_gui_distraction.py")
                WinGuiPair._shutdown_gui(win32_proc, win32_port, "win32_controls_app")

    @tier_marker("tier1", "windows")
    def test_e5_t1_06_process_kill_relaunch_recovery_and_query_filtering(self) -> None:
        with E2EEnv() as env, WinGuiPair() as pair, runtime_session() as rt:
            snap = rt.execute({"surface": "app", "app": "FMU E2E Target App", "diff": False})
            submit_uid = _extract_uid_for_line(snap, "Submit Action")
            self.assertTrue(submit_uid.startswith("@a"), f"Missing Submit Action UID in: {snap}")

            filtered = rt.execute(
                {"surface": "app", "app": "FMU E2E Target App", "query": "Submit Action"}
            )
            self.assertIn("Submit Action", filtered)
            self.assertNotIn("Enable Feature", filtered)

            unchanged = rt.execute({"surface": "app", "app": "FMU E2E Target App", "diff": True})
            self.assertIn("= unchanged (crc=", unchanged)

            assert pair.target_proc is not None
            old_pid = pair.target_pid
            pair.target_proc.kill()
            pair.target_proc.wait(timeout=5.0)
            pair.target_proc.communicate(timeout=3.0)
            pair.target_proc = None

            relaunched = WinGuiPair._spawn_gui("win_gui_target.py", [])
            env.track_process(relaunched)
            _new_hwnd, new_pid, new_port = WinGuiPair._wait_ready(relaunched, "win_gui_target.py", 15.0)
            self.assertNotEqual(new_pid, old_pid)
            Win32Inspect.wait_foreground_window(pair.distraction_hwnd, timeout=3.0)

            try:
                recovered = rt.execute(
                    {
                        "surface": "app",
                        "app": "FMU E2E Target App",
                        "steps": [{"op": "click", "uid": submit_uid}],
                        "diff": True,
                    }
                )
                self.assertNotIn("! errors:", recovered)
                self.assertIn(f"pid={new_pid}", recovered)
                new_state = WinGuiPair._query_ipc(new_port, relaunched, "get_state")
                self.assertEqual(new_state["submit_count"], 1)
            finally:
                WinGuiPair._shutdown_gui(relaunched, new_port, "win_gui_target.py")

    @tier_marker("tier2", "windows")
    def test_e5_t2_01_custom_canvas_unsupported_control_anti_fallback(self) -> None:
        GuardCls = _guard_cls()
        unsupported_cls = get_unsupported_error_type()
        with E2EEnv(), WinGuiPair() as pair, runtime_session() as rt:
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                raised_exc = False
                out = ""
                try:
                    out = rt.execute(
                        {
                            "surface": "app",
                            "app": "FMU E2E Target App",
                            "steps": [{"op": "click", "name": "Custom Unexposed Canvas"}],
                        }
                    )
                except unsupported_cls:
                    raised_exc = True

                self.assertTrue(
                    raised_exc or ("! errors:" in out) or ("Error:" in out),
                    f"Expected explicit UnsupportedBackgroundControlError or ! errors:, got: {out!r}",
                )

                app = rt.cua.getApp("FMU E2E Target App")
                handle_raised = False
                handle_out = ""
                try:
                    handle_out = app.click("Custom Unexposed Canvas").diff()
                except unsupported_cls:
                    handle_raised = True
                self.assertTrue(
                    handle_raised or ("! errors:" in handle_out) or ("Error:" in handle_out),
                    f"AppHandle must not fall back on custom canvas: {handle_out!r}",
                )
            rep = guard.stop()

            self.assertEqual(pair.get_target_state()["custom_canvas_clicks"], 0)
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)
            self.assertTrue(rep.focus_monitored)
            self.assertEqual(rep.focus_changes, 0)
            self.assertLessEqual(rep.cursor_moved_px, 1.0)
            self.assertTrue(rep.passed_background_invariant, f"Foreground fallback detected: {rep}")
            dist_state = pair.get_distraction_state()
            self.assertEqual(dist_state["text"], "KEEP_UNTOUCHED")
            self.assertEqual(dist_state["key_events"], 0)

    @tier_marker("tier2", "windows")
    def test_e5_t2_02_missing_app_nonexistent_app_and_invalid_window(self) -> None:
        with E2EEnv(), WinGuiPair(), runtime_session() as rt:
            missing_app = rt.execute({"surface": "app"})
            self.assertIn("Error:", missing_app)
            self.assertIn("app", missing_app.lower())

            no_app = rt.execute({"surface": "app", "app": "NonExistentWinApp_XYZ_999"})
            self.assertIn("Error:", no_app)
            self.assertIn("not found", no_app.lower())

            bad_win = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "window": "Nonexistent Window XYZ",
                }
            )
            self.assertIn("Error:", bad_win)
            self.assertIn("window", bad_win.lower())

            bad_idx = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "windowIndex": 999,
                }
            )
            self.assertIn("Error:", bad_idx)
            self.assertTrue("out of range" in bad_idx.lower() or "window" in bad_idx.lower())

    @tier_marker("tier2", "windows")
    def test_e5_t2_03_stale_closed_window_and_disabled_control(self) -> None:
        unsupported_cls = get_unsupported_error_type()
        with E2EEnv() as env, WinGuiPair() as pair, runtime_session() as rt:
            app = rt.cua.getApp("FMU E2E Target App")
            assert pair.target_proc is not None
            pair.target_proc.kill()
            pair.target_proc.wait(timeout=5.0)
            pair.target_proc.communicate(timeout=3.0)
            pair.target_proc = None

            t0 = time.perf_counter()
            stale_failed = False
            stale_out = ""
            try:
                stale_out = app.click("Submit Action").diff()
            except (RuntimeError, unsupported_cls):
                stale_failed = True
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 10.0, f"Stale window handle stalled COM/UIA for {elapsed:.2f}s")
            self.assertTrue(
                stale_failed or ("Error:" in stale_out) or ("! errors:" in stale_out),
                f"Expected explicit error on stale closed window, got: {stale_out!r}",
            )

            dis_proc, _dis_hwnd, _dis_pid, dis_port = _spawn_disabled_button_app()
            env.track_process(dis_proc)
            try:
                dis_failed = False
                dis_out = ""
                try:
                    dis_out = rt.execute(
                        {
                            "surface": "app",
                            "app": "FMU Disabled Control Target",
                            "steps": [{"op": "click", "name": "Disabled Action"}],
                        }
                    )
                except (RuntimeError, unsupported_cls):
                    dis_failed = True
                self.assertTrue(
                    dis_failed or ("! errors:" in dis_out) or ("Error:" in dis_out),
                    f"Disabled control must fail explicitly: {dis_out!r}",
                )
                self.assertEqual(WinGuiPair._query_ipc(dis_port, dis_proc, "get_state")["clicks"], 0)
            finally:
                WinGuiPair._shutdown_gui(dis_proc, dis_port, "disabled_control_app")

    @tier_marker("tier2", "windows")
    def test_e5_t2_04_missing_target_nonexistent_uid_and_upload_on_app(self) -> None:
        with E2EEnv(), WinGuiPair(), runtime_session() as rt:
            miss_target = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "click"}],
                }
            )
            self.assertIn("! errors:", miss_target)
            self.assertIn("missing target", miss_target.lower())

            bad_uid = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "click", "uid": "@a9999"}],
                }
            )
            self.assertIn("! errors:", bad_uid)
            self.assertIn("not found", bad_uid.lower())

            upload_err = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "upload", "uid": "@a1", "files": ["dummy.txt"]}],
                }
            )
            self.assertIn("! errors:", upload_err)
            self.assertIn("web", upload_err.lower())

    @tier_marker("tier2", "windows")
    def test_e5_t2_05_concurrent_app_handle_com_mta_safety(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), WinGuiPair() as pair, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                def _worker(idx: int) -> list[str]:
                    results: list[str] = []
                    for _round in range(3):
                        res = rt.execute(
                            {
                                "surface": "app",
                                "app": "FMU E2E Target App",
                                "agent": f"mta-worker-{idx}",
                                "diff": False,
                            }
                        )
                        results.append(res)
                    return results

                with ThreadPoolExecutor(max_workers=4) as pool:
                    futs = [pool.submit(_worker, i) for i in range(4)]
                    all_outputs = [out for fut in futs for out in fut.result(timeout=20.0)]

            rep = guard.stop()
            self.assertEqual(len(all_outputs), 12)
            for out in all_outputs:
                self.assertNotIn("RPC_E_CHANGED_MODE", out)
                self.assertNotIn("Error:", out)
                self.assertIn(f"pid={pair.target_pid}", out)
                self.assertIn("@a", out)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion during MTA test: {rep}")

    @tier_marker("tier2", "windows")
    def test_e5_t2_06_missing_step_parameters_explicit_errors(self) -> None:
        with E2EEnv(), WinGuiPair(), runtime_session() as rt:
            no_val = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "set", "name": "Target Input"}],
                }
            )
            self.assertIn("! errors:", no_val)
            self.assertIn("value", no_val.lower())

            no_key = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "key"}],
                }
            )
            self.assertIn("! errors:", no_key)
            self.assertIn("key", no_key.lower())

            empty_menu = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "menu", "path": []}],
                }
            )
            self.assertIn("! errors:", empty_menu)
            self.assertIn("menu", empty_menu.lower())

    @tier_marker("tier2", "windows")
    def test_e5_t2_07_browser_app_web_area_pruning_boundary(self) -> None:
        with E2EEnv(), E2EFixtureServer() as server, RealCdpBrowser() as cdp, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("chrome", server.url("/orders"))
            self.assertIn("Enterprise Order Management", tab.snapshot())

            exe_stem = Path(cdp.executable_path or "chrome").stem
            candidate_names = [exe_stem]
            if "edge" in exe_stem.lower():
                candidate_names.extend(["Microsoft Edge", "msedge"])
            else:
                candidate_names.extend(["Google Chrome", "Chromium", "chrome"])

            pruned_out = ""
            for name in candidate_names:
                out = rt.execute({"surface": "app", "app": name, "diff": False})
                if not out.startswith("Error: app not found"):
                    pruned_out = out
                    break
            self.assertTrue(pruned_out, f"Failed to inspect real browser via surface='app': {candidate_names}")
            self.assertIn("web_area: pruned", pruned_out.lower())
            self.assertNotIn("Inspect #ORD-425", pruned_out)


class TestWindowsE2EE6ScreenshotAndOCR(unittest.TestCase):
    """E6: Windows Native Occluded Screenshot & OCR."""

    @tier_marker("tier1", "windows")
    def test_e6_t1_02_occluded_printwindow_screenshot(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, WinGuiPair() as pair, runtime_session() as rt:
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)
            shot_file = env.root / "occluded_target.png"

            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                app = rt.cua.getApp("FMU E2E Target App")
                saved_path = app.screenshotValue(str(shot_file))
                ocr_img = rt.mac.execute({"imagePath": saved_path})
            rep = guard.stop()

            self.assertEqual(Path(saved_path).resolve(), shot_file.resolve())
            self.assertTrue(shot_file.is_file())
            w, h = _parse_png_info(shot_file)
            left, top, right, bottom = Win32Inspect.get_window_rect(pair.target_hwnd)
            self.assertEqual((w, h), (right - left, bottom - top))
            self.assertGreater(shot_file.stat().st_size, 1024)

            self.assertIn("# image-ocr", ocr_img)
            self.assertTrue(
                any(tok in ocr_img for tok in ("Submit Action", "Enable Feature", "Custom Unexposed", "Target")),
                f"Expected target UI text in occluded PrintWindow OCR, got: {ocr_img}",
            )
            self.assertNotIn("KEEP_UNTOUCHED", ocr_img)
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

    @tier_marker("tier1", "windows")
    def test_e6_t1_03_native_window_ocr_and_ocr_uid_click(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), WinGuiPair() as pair, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                ocr_out = rt.execute(
                    {
                        "surface": "app",
                        "app": "FMU E2E Target App",
                        "steps": [{"op": "ocr"}],
                    }
                )
                self.assertIn("[ocr:", ocr_out)
                self.assertIn("@ocr", ocr_out)

                ocr_uid = _extract_ocr_uid(ocr_out, "Submit Action")
                self.assertTrue(ocr_uid, f"Expected @ocr UID for 'Submit Action' in: {ocr_out}")
                click_out = rt.execute(
                    {
                        "surface": "app",
                        "app": "FMU E2E Target App",
                        "steps": [{"op": "click", "uid": ocr_uid}],
                        "diff": True,
                    }
                )
            rep = guard.stop()
            self.assertNotIn("! errors:", click_out)
            self.assertGreaterEqual(pair.get_target_state()["submit_count"], 1)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

    @tier_marker("tier2", "windows")
    def test_e6_t2_01_isiconic_minimized_window_screenshot_boundary(self) -> None:
        with E2EEnv() as env, WinGuiPair() as pair, runtime_session() as rt:
            _show_window_minimized(pair.target_hwnd)
            self.assertTrue(
                _poll_until(lambda: Win32Inspect.is_iconic(pair.target_hwnd), timeout=3.0),
                "Target window did not become IsIconic() == True after SW_MINIMIZE",
            )
            Win32Inspect.wait_foreground_window(pair.distraction_hwnd, timeout=3.0)

            shot1 = env.root / "minimized_val.png"
            shot2 = env.root / "minimized_step.png"
            app = rt.cua.getApp("FMU E2E Target App")

            with self.assertRaises(RuntimeError) as ctx:
                app.screenshotValue(str(shot1))
            err_msg = str(ctx.exception).lower()
            self.assertTrue(
                any(k in err_msg for k in ("minimized", "iconic", "isiconic", "restore")),
                f"Expected explicit minimized/IsIconic error, got: {ctx.exception}",
            )

            step_out = rt.execute(
                {
                    "surface": "app",
                    "app": "FMU E2E Target App",
                    "steps": [{"op": "screenshot", "value": str(shot2)}],
                }
            )
            self.assertTrue("! errors:" in step_out or "Error:" in step_out, f"Got: {step_out}")
            self.assertTrue(
                Win32Inspect.is_iconic(pair.target_hwnd),
                "Minimized window MUST remain IsIconic() == True (never SW_RESTORE)",
            )
            self.assertFalse(shot1.exists() and shot1.stat().st_size == 0)
            self.assertFalse(shot2.exists() and shot2.stat().st_size == 0)

    @tier_marker("tier2", "windows")
    def test_e6_t2_02_invalid_and_windows_reserved_screenshot_paths(self) -> None:
        with E2EEnv(), WinGuiPair(), runtime_session() as rt:
            app = rt.cua.getApp("FMU E2E Target App")
            for bad_path in ("CON.png", "NUL", r"C:\nonexistent_dir_xyz_999\nested\out.png"):
                out = rt.execute(
                    {
                        "surface": "app",
                        "app": "FMU E2E Target App",
                        "steps": [{"op": "screenshot", "value": bad_path}],
                    }
                )
                self.assertTrue(
                    "! errors:" in out or "Error:" in out,
                    f"Expected explicit error for invalid/reserved path {bad_path!r}, got: {out!r}",
                )
                with self.assertRaises(RuntimeError):
                    app.screenshotValue(bad_path)

    @tier_marker("tier2", "windows")
    def test_e6_t2_03_ocr_missing_corrupt_and_blank_image(self) -> None:
        with E2EEnv() as env, runtime_session() as rt:
            missing = rt.mac.execute({"imagePath": str(env.root / "does_not_exist.png")})
            self.assertIn("Error:", missing)

            corrupt = env.root / "corrupt.png"
            corrupt.write_bytes(b"NOT_A_VALID_PNG_FILE_12345")
            corrupt_out = rt.mac.execute({"imagePath": str(corrupt)})
            self.assertIn("Error:", corrupt_out)

            blank = env.root / "blank_white.png"
            _write_blank_png(blank, 64, 64)
            blank_out = rt.mac.execute({"imagePath": str(blank)})
            self.assertIn("# image-ocr count=0", blank_out)


class TestWindowsE2EE7GuardAndE8IPC(unittest.TestCase):
    """E7 & E8: Windows IntrusionGuard & FMU_RUNTIME_ADDR Daemon IPC."""

    @tier_marker("tier1", "windows")
    def test_e7_t1_04_windows_background_intrusion_guard_passes(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), E2EFixtureServer() as server, WinGuiPair() as pair, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                tab = rt.cua.createBrowserTab("headless", server.url("/forms"))
                tab.fill("Full Name", "Windows Guard Pass").diff()
                app = rt.cua.getApp("FMU E2E Target App")
                app.set("Target Input", "guard-ok").click("Submit Action").diff()
            rep = guard.stop()

            self.assertTrue(rep.focus_monitored)
            self.assertEqual(rep.focus_probe_failures, 0)
            self.assertEqual(rep.focus_changes, 0)
            self.assertLessEqual(rep.cursor_moved_px, 1.0)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")
            self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)

    @tier_marker("tier2", "windows")
    def test_e7_t2_03_windows_guard_detects_focus_and_cursor_intrusion(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), WinGuiPair() as pair:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as focus_guard:
                time.sleep(0.10)
                Win32Inspect.set_foreground_window(pair.target_hwnd)
                time.sleep(0.25)
            focus_rep = focus_guard.stop()
            self.assertTrue(focus_rep.focus_monitored)
            self.assertGreaterEqual(focus_rep.focus_changes, 1)
            self.assertFalse(focus_rep.passed_background_invariant)

            self.assertTrue(Win32Inspect.wait_foreground_window(pair.distraction_hwnd, timeout=3.0))
            assert pair.anchor_pos is not None
            Win32Inspect.set_cursor_pos(pair.anchor_pos[0], pair.anchor_pos[1])
            time.sleep(0.05)

            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as cursor_guard:
                time.sleep(0.10)
                Win32Inspect.set_cursor_pos(pair.anchor_pos[0] + 45, pair.anchor_pos[1] + 45)
                time.sleep(0.15)
            cursor_rep = cursor_guard.stop()
            self.assertGreater(cursor_rep.cursor_moved_px, 1.0)
            self.assertFalse(cursor_rep.passed_background_invariant)

    @tier_marker("tier1", "windows")
    def test_e8_t1_02_and_t2_04_windows_runtime_addr_daemon_and_lock(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as server:
            r1 = run_cli(
                json.dumps(
                    {
                        "code": (
                            f'let tab = await cua.createBrowserTab("headless", "{server.url("/pricing")}"); '
                            "return await tab.snapshot();"
                        )
                    }
                ),
                env=env,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("Generate Quote Token", r1.stdout)

            r2 = run_cli(
                json.dumps({"code": 'await tab.click("Generate Quote Token");'}),
                env=env,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("ENT-1000-OK", r2.stdout)

            dup = run_cli("--daemon", env.runtime_addr, env=env, timeout=10.0)
            self.assertEqual(dup.returncode, 0, dup.stderr)

            r3 = run_cli(
                json.dumps({"code": "return await cua.getState();"}),
                env=env,
            )
            self.assertEqual(r3.returncode, 0, r3.stderr)
            self.assertIn("TabHandle", r3.stdout)

            shut = run_cli("--shutdown", env=env)
            self.assertEqual(shut.returncode, 0, shut.stderr)
            self.assertIn("# fmu daemon stopped", shut.stdout)


class TestWindowsE2ETier3Pairwise(unittest.TestCase):
    """Tier 3: Windows Cross-Feature Pairwise Combinations."""

    @tier_marker("tier3", "windows")
    def test_tier3_e5_e6_occluded_screenshot_ocr_click_diff(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, WinGuiPair() as pair, runtime_session() as rt:
            shot = env.root / "t3_occluded.png"
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                app = rt.cua.getApp("FMU E2E Target App")
                saved = app.screenshotValue(str(shot))
                _parse_png_info(Path(saved))
                ocr_out = app.ocr().diff()
                ocr_uid = _extract_ocr_uid(ocr_out, "Submit Action")
                self.assertTrue(ocr_uid, f"Expected OCR UID for Submit Action in: {ocr_out}")
                click_diff = rt.execute(
                    {
                        "surface": "app",
                        "app": "FMU E2E Target App",
                        "steps": [{"op": "click", "uid": ocr_uid}],
                        "diff": True,
                    }
                )
            rep = guard.stop()
            self.assertNotIn("! errors:", click_diff)
            self.assertTrue(
                any(l.startswith(("~ ", "+ ", "- ")) for l in click_diff.splitlines()),
                f"Expected diff lines after OCR click: {click_diff}",
            )
            self.assertGreaterEqual(pair.get_target_state()["submit_count"], 1)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

    @tier_marker("tier3", "windows")
    def test_tier3_e2_e7_parallel_tab_and_win_app_under_guard(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), E2EFixtureServer() as server, WinGuiPair() as pair, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                par_out = rt.execute_parallel(
                    [
                        {
                            "agent": "win-web",
                            "code": (
                                f'let tab = await cua.createBrowserTab("headless", "{server.url("/pricing")}"); '
                                'await tab.moveCursor("Generate Quote Token"); '
                                'await tab.click("Generate Quote Token");'
                            ),
                        },
                        {
                            "agent": "win-app",
                            "code": (
                                'let app = await cua.getApp("FMU E2E Target App"); '
                                'await app.set("Target Input", "parallel-win"); '
                                'await app.click("Submit Action");'
                            ),
                        },
                    ]
                )
                cursors = rt.get_cursors()
            rep = guard.stop()

            self.assertIn("=== [win-web] ===", par_out)
            self.assertIn("ENT-1000-OK", par_out)
            self.assertIn("=== [win-app] ===", par_out)
            self.assertIn('agent="win-web" surface=web', cursors)
            self.assertIn('agent="win-app" surface=app', cursors)
            self.assertEqual(pair.get_target_state()["entry_text"], "parallel-win")
            self.assertGreaterEqual(pair.get_target_state()["submit_count"], 1)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

    @tier_marker("tier3", "windows")
    def test_tier3_e5_e4_e7_multi_agent_session_registry_isolation(self) -> None:
        from fmu.sessions import CallerIdentity, proc_info

        GuardCls = _guard_cls()
        with E2EEnv() as env, E2EFixtureServer() as server, runtime_session() as rt:
            with RealExtensionBrowser(
                bridge_port=env.bridge_port,
                runtime=rt,
                user_url=server.url("/pricing"),
                window_size=(720, 520),
                window_pos=(50, 50),
            ), WinGuiPair() as pair:
                p_alpha = proc_info(os.getpid())
                p_beta = proc_info(pair.target_proc.pid)
                self.assertIsNotNone(p_alpha)
                self.assertIsNotNone(p_beta)
                assert p_alpha is not None and p_beta is not None
                id_alpha = CallerIdentity("Codex", p_alpha.pid, p_alpha.start, "IsoAlpha")
                id_beta = CallerIdentity("Claude", p_beta.pid, p_beta.start, "IsoBeta")

                with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        fut_alpha = pool.submit(
                            rt.execute_for_client,
                            {
                                "code": (
                                    f'let tab = await cua.createBrowserTab("chrome", "{server.url("/orders")}", {{"sessionLabel": "IsoAlpha"}}); '
                                    'await tab.click("Inspect #ORD-409");'
                                )
                            },
                            id_alpha,
                        )
                        fut_beta = pool.submit(
                            rt.execute_for_client,
                            {
                                "code": (
                                    f'let tab = await cua.createBrowserTab("chrome", "{server.url("/forms")}", {{"sessionLabel": "IsoBeta"}}); '
                                    'let app = await cua.getApp("FMU E2E Target App"); '
                                    'await app.set("Target Input", "iso-beta-app"); '
                                    'await app.click("Submit Action");'
                                )
                            },
                            id_beta,
                        )
                        out_alpha = fut_alpha.result(timeout=45.0)
                        out_beta = fut_beta.result(timeout=45.0)

                    sessions = rt.execute({"agentSessions": True})
                    sessions_json = json.loads(rt.execute({"agentSessions": {"format": "json"}}))
                    tabs_alpha = rt.execute_for_client({"listTabs": True}, id_alpha)
                    close_alpha = rt.execute_for_client({"closeMyTabs": True}, id_alpha)
                    tabs_after = rt.execute({"listTabs": True})
                    sessions_after = {
                        s["id"]: s["tabs"]
                        for s in json.loads(rt.execute({"agentSessions": {"format": "json"}}))
                    }
                rep = guard.stop()

                self.assertIn("Approve #ORD-409", out_alpha)
                self.assertNotIn("! errors:", out_beta)
                self.assertIn("IsoAlpha", sessions)
                self.assertIn("IsoBeta", sessions)
                self.assertGreaterEqual(len(sessions_json), 2)
                self.assertIn("/orders", tabs_alpha)
                self.assertIn("chrome=", close_alpha)
                self.assertIn("/forms", tabs_after)
                self.assertNotIn("/orders", tabs_after)
                self.assertEqual(sessions_after.get("codex1"), 0)
                self.assertEqual(sessions_after.get("claude1"), 1)
                self.assertEqual(pair.get_target_state()["entry_text"], "iso-beta-app")
                self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")
                rt.execute({"closeMyTabs": {"all": True}})


class TestWindowsE2ETier4Workflows(unittest.TestCase):
    """Tier 4: Real-World Windows End-to-End Workflows."""

    @tier_marker("tier4", "windows")
    def test_wf01_windows_distraction_zero_focus_zero_cursor_drift(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, E2EFixtureServer() as server, runtime_session() as rt:
            upload_file = env.root / "wf01_po.txt"
            upload_file.write_text("WF01_SIGNED_PO_CONTENT\n", encoding="utf-8")
            shot_file = env.root / "wf01_occluded.png"

            with RealExtensionBrowser(
                bridge_port=env.bridge_port,
                runtime=rt,
                user_url=server.url("/pricing"),
                window_size=(720, 520),
                window_pos=(50, 50),
            ), WinGuiPair() as pair:
                self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)
                with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                    def _drive_native() -> str:
                        app = rt.cua.getApp("FMU E2E Target App")
                        diff_out = (
                            app.set("Target Input", "wf01-uia")
                            .click("Submit Action")
                            .click("Enable Feature")
                            .diff()
                        )
                        saved_shot = app.screenshotValue(str(shot_file))
                        return f"{diff_out}\nSHOT={saved_shot}"

                    def _drive_mv3_web() -> tuple[str, str]:
                        tab = rt.cua.createBrowserTab(
                            "chrome", server.url("/forms"), {"sessionLabel": "WF01"}
                        )
                        submit_out = (
                            tab.fill("Full Name", "WF01 Real User")
                            .fill("Notes", "Occluded MV3 background form")
                            .select("Role", "editor")
                            .click("Accept Terms")
                            .upload("Attachment", str(upload_file))
                            .click("Submit Form")
                            .waitFor({"text": "Form Submitted"})
                            .text("#form-result")
                            .flush()
                        )
                        dl_url_js = json.dumps(server.url("/download/csv"))
                        tab.eval(
                            f"(() => {{ const a = document.createElement('a'); a.href = {dl_url_js}; "
                            "a.download = 'e2e-report.csv'; document.body.appendChild(a); a.click(); a.remove(); return true; })()"
                        ).flush()
                        dl_deadline = time.perf_counter() + 10.0
                        dl_path: Path | None = None
                        while time.perf_counter() < dl_deadline:
                            found = list(env.download_dir.glob("e2e-report*.csv"))
                            if found:
                                dl_path = found[0]
                                break
                            time.sleep(0.1)
                        assert dl_path is not None, f"Download missing in {env.download_dir}"
                        dl_text = dl_path.read_text(encoding="utf-8")
                        return submit_out, dl_text

                    with ThreadPoolExecutor(max_workers=2) as pool:
                        fut_native = pool.submit(_drive_native)
                        fut_web = pool.submit(_drive_mv3_web)
                        native_res = fut_native.result(timeout=30.0)
                        web_submit_out, web_dl_text = fut_web.result(timeout=30.0)
                rep = guard.stop()

                self.assertTrue(rep.focus_monitored)
                self.assertEqual(rep.focus_changes, 0)
                self.assertLessEqual(rep.cursor_moved_px, 1.0)
                self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")
                self.assertEqual(Win32Inspect.get_foreground_window(), pair.distraction_hwnd)

                dist_state = pair.get_distraction_state()
                self.assertEqual(dist_state["text"], "KEEP_UNTOUCHED")
                self.assertEqual(dist_state["key_events"], 0)

                tgt_state = pair.get_target_state()
                self.assertEqual(tgt_state["entry_text"], "wf01-uia")
                self.assertGreaterEqual(tgt_state["submit_count"], 1)
                self.assertTrue(tgt_state["feature_enabled"])

                self.assertIn("SHOT=", native_res)
                w, h = _parse_png_info(shot_file)
                self.assertGreaterEqual(w, 400)
                self.assertGreaterEqual(h, 300)

                self.assertIn("WF01 Real User", web_submit_out)
                self.assertIn("wf01_po.txt", web_submit_out)
                self.assertIn("id,name,status", web_dl_text)

                rt.execute({"closeMyTabs": {"all": True}})

    @tier_marker("tier4", "windows")
    def test_wf02_windows_inbox_notepad_and_real_edge_chrome_cdp_background(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, E2EFixtureServer() as server, _owned_notepad(env) as notepad:
            with RealCdpBrowser(
                browser="auto",
                window_size=(720, 520),
                window_pos=(50, 50),
                set_env=True,
            ), runtime_session() as rt:
                dist_proc, dist_hwnd, dist_port = _spawn_distraction_only()
                env.track_process(dist_proc)
                try:
                    with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                        np_snap = rt.execute({"surface": "app", "app": "Notepad", "window": notepad.title, "diff": False})
                        self.assertIn("@a", np_snap)
                        edit_uid = (
                            _extract_uid_for_line(np_snap, "edit")
                            or _extract_uid_for_line(np_snap, "document")
                            or _extract_uid_for_line(np_snap, "textarea")
                            or _extract_uid_for_line(np_snap, "textfield")
                        )
                        self.assertTrue(edit_uid.startswith("@a"), f"Missing Notepad text editor UID in: {np_snap}")
                        np_out = rt.execute(
                            {
                                "surface": "app",
                                "app": "Notepad",
                                "window": notepad.title,
                                "steps": [{"op": "set", "uid": edit_uid, "value": "FMU_WF02_NOTEPAD_BG"}],
                                "diff": True,
                            }
                        )
                        np_after = rt.execute({"surface": "app", "app": "Notepad", "window": notepad.title, "diff": False})
                        self.assertEqual(Win32Inspect.get_foreground_window(), dist_hwnd, "Notepad took focus")

                        tab = rt.cua.createBrowserTab("chrome", server.url("/forms"))
                        self.assertEqual(Win32Inspect.get_foreground_window(), dist_hwnd, "CDP tab creation took focus")
                        cdp_out = (
                            tab.fill("Full Name", "WF02 Edge CDP User")
                            .fill("Notes", "Real CDP background ok")
                            .select("Role", "admin")
                            .click("Submit Form")
                            .waitFor({"text": "Form Submitted"})
                            .text("#form-result")
                            .flush()
                        )
                        self.assertEqual(Win32Inspect.get_foreground_window(), dist_hwnd, "CDP form actions took focus")
                    rep = guard.stop()

                    self.assertNotIn("! errors:", np_out)
                    self.assertIn("FMU_WF02_NOTEPAD_BG", np_after)
                    self.assertIn("WF02 Edge CDP User", cdp_out)
                    self.assertIn("admin", cdp_out)

                    self.assertTrue(rep.focus_monitored)
                    self.assertEqual(rep.focus_changes, 0)
                    self.assertLessEqual(rep.cursor_moved_px, 1.0)
                    self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")
                    self.assertEqual(Win32Inspect.get_foreground_window(), dist_hwnd)

                    dist_state = WinGuiPair._query_ipc(dist_port, dist_proc, "get_state")
                    self.assertEqual(dist_state["text"], "KEEP_UNTOUCHED")
                    self.assertEqual(dist_state["key_events"], 0)
                finally:
                    WinGuiPair._shutdown_gui(dist_proc, dist_port, "win_gui_distraction.py")


if __name__ == "__main__":
    unittest.main(verbosity=2)
