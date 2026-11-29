# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows ProcessInspector using Toolhelp32, OpenProcess/GetProcessTimes, and GetExtendedTcpTable."""

from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import os
import socket
import struct
from typing import Any

ULONG_PTR = ctypes.c_size_t

_AF_INET = 2
_TCP_TABLE_OWNER_PID_CONNECTIONS = 4
_ERROR_INSUFFICIENT_BUFFER = 122
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_FILETIME_EPOCH_DIFF_SEC = 11644473600.0


class MIB_TCPROW_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ("dwState", wt.DWORD),
        ("dwLocalAddr", wt.DWORD),
        ("dwLocalPort", wt.DWORD),
        ("dwRemoteAddr", wt.DWORD),
        ("dwRemotePort", wt.DWORD),
        ("dwOwningPid", wt.DWORD),
    ]


class MIB_TCPTABLE_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ("dwNumEntries", wt.DWORD),
        ("table", MIB_TCPROW_OWNER_PID * 1),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ULONG_PTR),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * wt.MAX_PATH),
    ]


def _iphlpapi() -> ctypes.WinDLL:  # type: ignore[name-defined]
    dll = ctypes.WinDLL("iphlpapi", use_last_error=False)
    dll.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wt.DWORD),
        wt.BOOL,
        wt.ULONG,
        ctypes.c_int,
        wt.ULONG,
    ]
    dll.GetExtendedTcpTable.restype = wt.DWORD
    return dll


def _kernel32() -> ctypes.WinDLL:  # type: ignore[name-defined]
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    dll.OpenProcess.restype = wt.HANDLE
    dll.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    dll.GetExitCodeProcess.restype = wt.BOOL
    dll.GetProcessTimes.argtypes = [
        wt.HANDLE,
        wt.LPFILETIME,
        wt.LPFILETIME,
        wt.LPFILETIME,
        wt.LPFILETIME,
    ]
    dll.GetProcessTimes.restype = wt.BOOL
    dll.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    dll.CreateToolhelp32Snapshot.restype = wt.HANDLE
    dll.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    dll.Process32FirstW.restype = wt.BOOL
    dll.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    dll.Process32NextW.restype = wt.BOOL
    dll.CloseHandle.argtypes = [wt.HANDLE]
    dll.CloseHandle.restype = wt.BOOL
    return dll


def _match_tcp_owner_pid(
    buf: Any,
    peer_ip: str,
    peer_port: int,
    srv_ip: str,
    srv_port: int,
) -> int | None:
    try:
        peer_dword = struct.unpack("<I", socket.inet_aton(peer_ip))[0]
        srv_dword = struct.unpack("<I", socket.inet_aton(srv_ip))[0]
    except OSError:
        return None
    if len(buf) < ctypes.sizeof(wt.DWORD):
        return None
    count = int(wt.DWORD.from_buffer(buf).value)
    if count <= 0 or len(buf) < ctypes.sizeof(MIB_TCPTABLE_OWNER_PID):
        return None
    row_offset = MIB_TCPTABLE_OWNER_PID.table.offset
    if row_offset + count * ctypes.sizeof(MIB_TCPROW_OWNER_PID) > len(buf):
        return None
    rows = (MIB_TCPROW_OWNER_PID * count).from_buffer(buf, row_offset)
    for row in rows:
        local_port = socket.ntohs(int(row.dwLocalPort) & 0xFFFF)
        remote_port = socket.ntohs(int(row.dwRemotePort) & 0xFFFF)
        if (
            int(row.dwLocalAddr) == peer_dword
            and local_port == peer_port
            and int(row.dwRemoteAddr) == srv_dword
            and remote_port == srv_port
        ):
            owning_pid = int(row.dwOwningPid)
            return owning_pid if owning_pid > 0 else None
    return None


class WindowsProcessInspector:
    """Win32 process genealogy and IPv4 loopback TCP peer PID resolver."""

    def resolve_peer_pid(self, conn: Any) -> int | None:
        try:
            peer = conn.getpeername()
            local = conn.getsockname()
        except (OSError, AttributeError, TypeError, ValueError):
            return None
        if not isinstance(peer, tuple) or not isinstance(local, tuple) or len(peer) < 2 or len(local) < 2:
            return None
        try:
            peer_ip = str(peer[0])
            peer_port = int(peer[1])
            srv_ip = str(local[0])
            srv_port = int(local[1])
            socket.inet_aton(peer_ip)
            socket.inet_aton(srv_ip)
        except (OSError, TypeError, ValueError):
            return None
        if not (1 <= peer_port <= 65535 and 1 <= srv_port <= 65535):
            return None

        try:
            iphlpapi = _iphlpapi()
        except (OSError, AttributeError):
            return None

        size = wt.DWORD(0)
        rc = int(
            iphlpapi.GetExtendedTcpTable(
                None,
                ctypes.byref(size),
                False,
                _AF_INET,
                _TCP_TABLE_OWNER_PID_CONNECTIONS,
                0,
            )
        )
        buf: Any = None
        attempts = 0
        while rc == _ERROR_INSUFFICIENT_BUFFER and size.value > 0 and attempts < 6:
            attempts += 1
            buf = ctypes.create_string_buffer(size.value)
            rc = int(
                iphlpapi.GetExtendedTcpTable(
                    buf,
                    ctypes.byref(size),
                    False,
                    _AF_INET,
                    _TCP_TABLE_OWNER_PID_CONNECTIONS,
                    0,
                )
            )
        if rc != 0 or buf is None:
            return None
        return _match_tcp_owner_pid(buf, peer_ip, peer_port, srv_ip, srv_port)

    def proc_info(self, pid: int) -> tuple[int, int, str, float] | None:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            return None
        if pid_int <= 0:
            return None

        try:
            kernel32 = _kernel32()
        except (OSError, AttributeError):
            return None

        hproc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid_int)
        if not hproc:
            return None
        try:
            exit_code = wt.DWORD(0)
            if not kernel32.GetExitCodeProcess(hproc, ctypes.byref(exit_code)):
                return None
            if int(exit_code.value) != _STILL_ACTIVE:
                return None
            creation_ft = wt.FILETIME()
            exit_ft = wt.FILETIME()
            kernel_ft = wt.FILETIME()
            user_ft = wt.FILETIME()
            if not kernel32.GetProcessTimes(
                hproc,
                ctypes.byref(creation_ft),
                ctypes.byref(exit_ft),
                ctypes.byref(kernel_ft),
                ctypes.byref(user_ft),
            ):
                return None
            ticks_100ns = (int(creation_ft.dwHighDateTime) << 32) | int(creation_ft.dwLowDateTime)
            start_time = (ticks_100ns / 10_000_000.0 - _FILETIME_EPOCH_DIFF_SEC) if ticks_100ns > 0 else 0.0
        finally:
            kernel32.CloseHandle(hproc)

        snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if not snap or snap == invalid_handle:
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = bool(kernel32.Process32FirstW(snap, ctypes.byref(entry)))
            while ok:
                if int(entry.th32ProcessID) == pid_int:
                    return (
                        pid_int,
                        int(entry.th32ParentProcessID),
                        str(entry.szExeFile),
                        float(start_time),
                    )
                entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                ok = bool(kernel32.Process32NextW(snap, ctypes.byref(entry)))
        finally:
            kernel32.CloseHandle(snap)
        return None

    def proc_cwd(self, pid: int) -> str | None:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            return None
        if pid_int == os.getpid():
            return os.getcwd()
        return None
