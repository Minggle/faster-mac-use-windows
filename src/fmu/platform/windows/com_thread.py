# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Dedicated windowless COM MTA (COINIT_MULTITHREADED) worker thread for Windows UI Automation."""

from __future__ import annotations

from concurrent.futures import Future
import queue
import sys
import threading
from typing import Any, Callable, TypeVar

T = TypeVar("T")

_STOP = object()
_COINIT_MULTITHREADED = 0x0
_S_OK = 0
_S_FALSE = 1


class ComMtaThread:
    """Runs all UIAutomation COM calls on a single windowless COINIT_MULTITHREADED daemon thread."""

    def __init__(
        self,
        *,
        name: str = "fmu-win-uia",
        connection_timeout_ms: int = 2000,
        transaction_timeout_ms: int = 5000,
    ) -> None:
        self._name = name
        self._connection_timeout_ms = int(connection_timeout_ms)
        self._transaction_timeout_ms = int(transaction_timeout_ms)
        self._lock = threading.Lock()
        self._queue: queue.Queue[Any] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._tid: int | None = None
        self._ready_event = threading.Event()
        self._init_error: BaseException | None = None
        self._uia: Any = None
        self._uia_mod: Any = None
        self._closing = False

    @property
    def uia_module(self) -> Any:
        return self._uia_mod

    @property
    def thread_id(self) -> int | None:
        return self._tid

    def is_running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and not self._closing:
                return
            self._closing = False
            self._init_error = None
            self._ready_event.clear()
            self._queue = queue.Queue()
            t = threading.Thread(target=self._worker_main, name=self._name, daemon=True)
            self._thread = t
            t.start()
        self._ready_event.wait(timeout=15.0)
        if not self._ready_event.is_set():
            raise TimeoutError(f"Timed out initializing COM MTA thread {self._name!r}")
        if self._init_error is not None:
            raise self._init_error

    def _worker_main(self) -> None:
        import ctypes

        self._tid = threading.get_ident()
        sys.coinit_flags = _COINIT_MULTITHREADED  # type: ignore[attr-defined]

        ole32 = ctypes.WinDLL("ole32", use_last_error=False)  # type: ignore[attr-defined]
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None

        hr = int(ole32.CoInitializeEx(None, _COINIT_MULTITHREADED))
        co_initialized = hr in (_S_OK, _S_FALSE)
        # RPC_E_CHANGED_MODE (0x80010106 == -2147417850) should not happen on a fresh worker thread;
        # any other negative HRESULT is a hard COM failure.
        if hr < 0:
            self._init_error = OSError(hr, f"CoInitializeEx(COINIT_MULTITHREADED) failed: 0x{hr & 0xFFFFFFFF:08X}")
            self._ready_event.set()
            return

        try:
            import comtypes
            import comtypes.client

            uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
            uia: Any = None
            try:
                uia = comtypes.client.CreateObject(
                    uia_mod.CUIAutomation8._reg_clsid_,
                    interface=uia_mod.IUIAutomation2,
                    clsctx=comtypes.CLSCTX_INPROC_SERVER,
                )
                try:
                    uia.ConnectionTimeout = self._connection_timeout_ms
                    uia.TransactionTimeout = self._transaction_timeout_ms
                except Exception:
                    pass
            except Exception:
                uia = comtypes.client.CreateObject(
                    uia_mod.CUIAutomation._reg_clsid_,
                    interface=uia_mod.IUIAutomation,
                    clsctx=comtypes.CLSCTX_INPROC_SERVER,
                )

            self._uia_mod = uia_mod
            self._uia = uia
            self._ready_event.set()

            while True:
                item = self._queue.get()
                if item is _STOP:
                    break
                fn, fut = item
                if not fut.set_running_or_notify_cancel():
                    continue
                try:
                    res = fn(self._uia)
                except BaseException as exc:
                    fut.set_exception(exc)
                else:
                    fut.set_result(res)
        except BaseException as exc:
            self._init_error = exc
            self._ready_event.set()
        finally:
            if self._uia is not None:
                try:
                    self._uia.RemoveAllEventHandlers()
                except Exception:
                    pass
            self._uia = None
            self._uia_mod = None
            self._tid = None
            if co_initialized:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass

    def submit(self, fn: Callable[[Any], T], timeout: float = 8.0) -> T:
        if threading.get_ident() == self._tid and self._uia is not None:
            return fn(self._uia)
        self._ensure_started()
        if threading.get_ident() == self._tid and self._uia is not None:
            return fn(self._uia)
        fut: Future[T] = Future()
        self._queue.put((fn, fut))
        try:
            return fut.result(timeout=timeout)
        except TimeoutError:
            fut.cancel()
            raise

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._lock:
            t = self._thread
            if t is None:
                return
            self._closing = True
            q = self._queue

        while True:
            try:
                item = q.get_nowait()
            except queue.Empty:
                break
            if item is _STOP:
                continue
            _, fut = item
            if not fut.done():
                fut.set_exception(RuntimeError("COM MTA thread shutting down"))

        q.put(_STOP)
        if t.is_alive() and threading.get_ident() != self._tid:
            t.join(timeout=timeout)
        with self._lock:
            if self._thread is t and not t.is_alive():
                self._thread = None
                self._closing = False
