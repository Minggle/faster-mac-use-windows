# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Outbound MV3 Chrome extension WebSocket bridge, CDP/Page adapters, and upload/download streaming helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import sys
import threading
import time
from typing import Any, Callable

from fmu.browser_cdp import (
    _BROWSER_OPS_ERRORS,
    _preview_enabled,
    normalize_step_dict,
)
from fmu.browser_runtime_js import IN_PAGE_RUNTIME_JS, _FMU_RUNTIME_VERSION
from fmu.mac_engine import USER_STOPPED_ERROR, is_user_stopped

MAX_INLINE_UPLOAD_BYTES = 25 * 1024 * 1024

MAX_CHUNKED_UPLOAD_BYTES: int | None = None
UPLOAD_CHUNK_BYTES = 2 * 1024 * 1024
UPLOAD_STREAM_CHUNK_BYTES = 256 * 1024


def _build_inline_files_payload(
    file_list: list[str],
    max_total_bytes: int = MAX_INLINE_UPLOAD_BYTES,
) -> tuple[list[dict[str, str]], str]:
    """Read local files into base64 File payloads; return (items, skip_reason) where skip_reason explains an empty result."""
    paths = [Path(str(f)).expanduser() for f in file_list]
    try:
        missing = next((p for p in paths if not p.is_file()), None)
        if missing is not None:
            return [], f"file not found: {missing}"
        total_bytes = sum(p.stat().st_size for p in paths)
        if total_bytes > max_total_bytes:
            return [], (
                f"{total_bytes / 1048576:.1f} MB across {len(paths)} file(s) exceeds the "
                f"{max_total_bytes / 1048576:.0f} MB inline cap; upload in smaller batches"
            )
        return [
            {
                "name": p.name,
                "type": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                "dataB64": base64.b64encode(p.read_bytes()).decode("ascii"),
            }
            for p in paths
        ], ""
    except OSError as exc:
        return [], f"cannot read upload file: {exc}"


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _call_build_inline_files_payload(file_list: list[str]) -> tuple[list[dict[str, str]], str]:
    be_mod = sys.modules.get("fmu.browser_engine")
    fn = getattr(be_mod, "_build_inline_files_payload", None) if be_mod is not None else None
    if callable(fn) and fn is not _build_inline_files_payload:
        return fn(file_list)
    return _build_inline_files_payload(file_list)


def _call_is_user_stopped() -> bool:
    be_mod = sys.modules.get("fmu.browser_engine")
    fn = getattr(be_mod, "is_user_stopped", None) if be_mod is not None else None
    if callable(fn) and fn is not is_user_stopped:
        return bool(fn())
    return bool(is_user_stopped())


class ExtensionWebSocketBridge:
    """RFC 6455 localhost WebSocket server for the outbound MV3 extension bridge (0 Chrome 144 modal popups)."""

    def __init__(
        self,
        preferred_port: int | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        if preferred_port is None:
            preferred_port = int(os.environ.get("FMU_BRIDGE_PORT", "19222"))
        self.preferred_port = preferred_port
        self.port: int = 0
        self.port_fallback_reason: str | None = None
        self.on_event = on_event
        self._srv_sock: socket.socket | None = None
        self._client_sock: socket.socket | None = None
        self._client_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._hello_event = threading.Event()
        self._hello_info: dict[str, Any] = {}
        self.recent_downloads: list[dict[str, Any]] = []
        self._downloads_lock = threading.Lock()
        self._download_transfers: dict[str, dict[str, Any]] = {}
        self._upload_tokens_lock = threading.Lock()
        self._upload_tokens: dict[str, dict[str, Any]] = {}
        self._next_transfer_id = 1
        self._sent_runtime_version: str = ""
        self._next_req_id = 1
        self._pending: dict[int, tuple[threading.Event, list[Any]]] = {}
        self._pending_lock = threading.Lock()
        self._cdp_listeners: dict[int, list[Callable[[str, dict[str, Any]], None]]] = {}
        self._cdp_listeners_lock = threading.Lock()
        self._stopped = False
        self._start_server()

    def _start_server(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        bound = False
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                srv.bind(("127.0.0.1", self.preferred_port))
                bound = True
                break
            except OSError as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(0.04)
        if not bound:
            self.port_fallback_reason = str(last_err) if last_err else "address in use"
            srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        self.port = int(srv.getsockname()[1])
        self._srv_sock = srv
        t = threading.Thread(target=self._accept_loop, name="fmu-ext-ws-bridge", daemon=True)
        t.start()

    def ensure_preferred_port(self) -> None:
        if self._stopped or self.preferred_port == 0 or self.port == self.preferred_port or self.is_connected():
            return
        test_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            test_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            test_srv.bind(("127.0.0.1", self.preferred_port))
        except OSError:
            test_srv.close()
            return
        old_srv = self._srv_sock
        test_srv.listen(8)
        self._srv_sock = test_srv
        self.port = int(test_srv.getsockname()[1])
        self.port_fallback_reason = None
        if old_srv is not None:
            try:
                old_srv.close()
            except OSError:
                pass
        t = threading.Thread(target=self._accept_loop, name="fmu-ext-ws-bridge", daemon=True)
        t.start()

    def is_connected(self) -> bool:
        with self._client_lock:
            return self._client_sock is not None and self._ready_event.is_set()

    def wait_connected(self, timeout: float = 2.0) -> bool:
        self.ensure_preferred_port()
        return self._ready_event.wait(timeout=timeout) and self.is_connected()

    def get_status(self) -> dict[str, Any]:
        self.ensure_preferred_port()
        connected = self.is_connected()
        if connected and not self._hello_info:
            self._hello_event.wait(timeout=0.15)
        return {
            "connected": connected,
            "port": self.port,
            "preferredPort": self.preferred_port,
            "wsUrl": f"ws://127.0.0.1:{self.preferred_port}/ext",
            "portFallbackReason": self.port_fallback_reason,
            "client": dict(self._hello_info),
        }

    def _accept_loop(self) -> None:
        while not self._stopped and self._srv_sock is not None:
            try:
                conn, _ = self._srv_sock.accept()
            except OSError:
                break
            threading.Thread(
                target=self._handle_client, args=(conn,), name="fmu-ext-ws-client", daemon=True
            ).start()

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("WebSocket closed")
            buf.extend(chunk)
        return bytes(buf)

    MAX_WS_FRAME_BYTES: int = 128 * 1024 * 1024

    @staticmethod
    def _unmask_ws_payload(raw_payload: bytes | bytearray, mask_key: bytes) -> bytes:
        n = len(raw_payload)
        if n == 0 or not mask_key:
            return bytes(raw_payload)
        buf = bytearray(raw_payload)
        mv = memoryview(buf)
        step = 65536
        if n >= step:
            mask_block_int = int.from_bytes(mask_key * (step // 4), "little")
            full_end = n - (n % step)
            for off in range(0, full_end, step):
                mv[off : off + step] = (
                    int.from_bytes(mv[off : off + step], "little") ^ mask_block_int
                ).to_bytes(step, "little")
        else:
            full_end = 0
        rem = n - full_end
        if rem > 0:
            rem_mask = (mask_key * ((rem + 3) // 4))[:rem]
            mv[full_end:n] = (
                int.from_bytes(mv[full_end:n], "little") ^ int.from_bytes(rem_mask, "little")
            ).to_bytes(rem, "little")
        return bytes(buf)

    def _read_ws_frame_raw(self, sock: socket.socket) -> tuple[bool, int, bytes]:
        hdr = self._recv_exact(sock, 2)
        fin = (hdr[0] & 0x80) != 0
        opcode = hdr[0] & 0x0F
        masked = (hdr[1] & 0x80) != 0
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(sock, 8))[0]
        if length > self.MAX_WS_FRAME_BYTES:
            raise ValueError(
                f"WebSocket frame too large: {length} bytes (max {self.MAX_WS_FRAME_BYTES})"
            )
        mask_key = self._recv_exact(sock, 4) if masked else b""
        raw_payload = self._recv_exact(sock, length) if length > 0 else b""
        if masked and mask_key and length > 0:
            raw_payload = self._unmask_ws_payload(raw_payload, mask_key)
        return fin, opcode, raw_payload

    def _read_ws_message(self, sock: socket.socket) -> tuple[int, bytes]:
        msg_opcode: int | None = None
        fragments: list[bytes] = []
        total_len = 0
        while True:
            fin, opcode, payload = self._read_ws_frame_raw(sock)
            if opcode >= 0x8:
                if opcode == 0x8:
                    return 0x8, b""
                if opcode == 0x9:
                    self._send_ws_frame(sock, payload, opcode=0xA)
                continue
            if opcode in (0x1, 0x2):
                if fin and not fragments:
                    return opcode, payload
                msg_opcode = opcode
                fragments = [payload]
                total_len = len(payload)
                if total_len > self.MAX_WS_FRAME_BYTES:
                    raise ValueError(
                        f"WebSocket message too large: {total_len} bytes (max {self.MAX_WS_FRAME_BYTES})"
                    )
                if fin:
                    return msg_opcode, b"".join(fragments)
            elif opcode == 0x0:
                total_len += len(payload)
                if total_len > self.MAX_WS_FRAME_BYTES:
                    raise ValueError(
                        f"WebSocket message too large: {total_len} bytes (max {self.MAX_WS_FRAME_BYTES})"
                    )
                fragments.append(payload)
                if fin:
                    return (msg_opcode if msg_opcode is not None else 0x1), b"".join(fragments)

    def _send_ws_frame(self, sock: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
        header = bytearray([0x80 | (opcode & 0x0F)])
        n = len(payload)
        if n < 126:
            header.append(n)
        elif n <= 65535:
            header.append(126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", n))
        with self._send_lock:
            sock.sendall(bytes(header) + payload)

    @property
    def allow_file_scheme_access(self) -> bool | None:
        val = self._hello_info.get("allowFileSchemeAccess")
        return val if isinstance(val, bool) else None

    def register_upload_stream(self, path: Path, mime: str, ttl_s: float = 300.0) -> tuple[str, str]:
        now = time.monotonic()
        token = secrets.token_urlsafe(24)
        size = path.stat().st_size
        with self._upload_tokens_lock:
            expired = [k for k, v in self._upload_tokens.items() if float(v.get("expires", 0.0)) < now]
            for k in expired:
                self._upload_tokens.pop(k, None)
            self._upload_tokens[token] = {
                "path": path,
                "mime": mime or "application/octet-stream",
                "size": size,
                "expires": now + ttl_s,
            }
        return token, f"http://127.0.0.1:{self.port}/fmu-upload/{token}"

    def unregister_upload_stream(self, token: str) -> None:
        with self._upload_tokens_lock:
            self._upload_tokens.pop(token, None)

    def _handle_upload_stream_http(self, conn: socket.socket, method: str, path_only: str) -> None:
        try:
            token = path_only[len("/fmu-upload/") :]
            if not token or "/" in token or ".." in token:
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            now = time.monotonic()
            if method == "OPTIONS":
                with self._upload_tokens_lock:
                    entry = self._upload_tokens.get(token)
                    valid = entry is not None and float(entry.get("expires", 0.0)) >= now
                if not valid:
                    conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    return
                conn.sendall(
                    (
                        "HTTP/1.1 204 No Content\r\n"
                        "Access-Control-Allow-Origin: *\r\n"
                        "Access-Control-Allow-Methods: GET, OPTIONS\r\n"
                        "Access-Control-Allow-Headers: *\r\n"
                        "Access-Control-Allow-Private-Network: true\r\n"
                        "Content-Length: 0\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("ascii")
                )
                return
            if method != "GET":
                conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            with self._upload_tokens_lock:
                entry = self._upload_tokens.pop(token, None)
            if entry is None or float(entry.get("expires", 0.0)) < now:
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            file_path = Path(entry["path"])
            if not file_path.is_file():
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            size = file_path.stat().st_size
            mime = str(entry.get("mime") or "application/octet-stream").replace("\r", "").replace("\n", "")
            conn.settimeout(60.0)
            hdr = (
                "HTTP/1.1 200 OK\r\n"
                f"Content-Type: {mime}\r\n"
                f"Content-Length: {size}\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                "Access-Control-Allow-Private-Network: true\r\n"
                "Cache-Control: no-store\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            conn.sendall(hdr)
            with file_path.open("rb") as fp:
                while True:
                    chunk = fp.read(UPLOAD_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    conn.sendall(chunk)
        except _BROWSER_OPS_ERRORS:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(10.0)
            req_bytes = b""
            while b"\r\n\r\n" not in req_bytes and len(req_bytes) < 16384:
                chunk = conn.recv(4096)
                if not chunk:
                    conn.close()
                    return
                req_bytes += chunk
            header_text = req_bytes.decode("utf-8", errors="replace")
            first_line = header_text.split("\r\n", 1)[0]
            req_parts = first_line.split(" ", 2)
            if len(req_parts) >= 2:
                req_method = req_parts[0].upper()
                req_path = req_parts[1].split("?", 1)[0]
                if req_path.startswith("/fmu-upload/"):
                    self._handle_upload_stream_http(conn, req_method, req_path)
                    return
            key_match = re.search(r"(?i)^Sec-WebSocket-Key:\s*(.+?)\s*$", header_text, re.M)
            if not key_match:
                conn.close()
                return
            ws_key = key_match.group(1).strip()
            accept_val = base64.b64encode(
                hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept_val}\r\n\r\n"
            )
            conn.sendall(resp.encode("ascii"))
            conn.settimeout(None)

            with self._client_lock:
                if self._client_sock is not None:
                    try:
                        self._client_sock.close()
                    except OSError:
                        pass
                self._client_sock = conn
                self._sent_runtime_version = ""
                self._hello_info = {}
                self._hello_event.clear()
                self._ready_event.set()

            while not self._stopped:
                opcode, data = self._read_ws_message(conn)
                if opcode == 0x8:  # Close
                    break
                if opcode == 0x1:  # Text
                    try:
                        msg = json.loads(data.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    msg_type = msg.get("type")
                    if msg_type == "hello":
                        self._hello_info = msg
                        self._hello_event.set()
                        self._ready_event.set()
                        continue
                    if msg_type == "saveAgentDownload":
                        self._handle_save_agent_download(conn, msg)
                        continue
                    if msg_type == "saveAgentDownloadStart":
                        self._handle_save_agent_download_start(conn, msg)
                        continue
                    if msg_type == "saveAgentDownloadChunk":
                        self._handle_save_agent_download_chunk(conn, msg)
                        continue
                    if msg_type == "saveAgentDownloadEnd":
                        self._handle_save_agent_download_end(conn, msg)
                        continue
                    if msg_type == "cdpEvent":
                        tid_raw = msg.get("tabId")
                        cdp_method = msg.get("method")
                        if tid_raw is not None and isinstance(cdp_method, str):
                            with self._cdp_listeners_lock:
                                listeners = list(self._cdp_listeners.get(int(tid_raw), ()))
                            ev_params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                            for cb in listeners:
                                try:
                                    cb(cdp_method, ev_params)
                                except OSError:
                                    pass
                        continue
                    if msg_type and self.on_event is not None:
                        try:
                            self.on_event(msg)
                        except _BROWSER_OPS_ERRORS:
                            pass
                        continue
                    req_id = msg.get("id")
                    if req_id is not None:
                        with self._pending_lock:
                            waiter = self._pending.pop(int(req_id), None)
                        if waiter is not None:
                            ev, box = waiter
                            box.append(msg.get("result"))
                            box.append(msg.get("error"))
                            ev.set()
        except _BROWSER_OPS_ERRORS:
            pass
        finally:
            self._cleanup_abandoned_download_transfers(conn)
            was_active_ws = False
            with self._client_lock:
                if self._client_sock is conn:
                    was_active_ws = True
                    self._client_sock = None
                    self._sent_runtime_version = ""
                    self._ready_event.clear()
            if was_active_ws:
                with self._pending_lock:
                    for _, (ev, box) in list(self._pending.items()):
                        if not box:
                            box.extend([None, "Extension WebSocket disconnected"])
                        ev.set()
                self._pending.clear()
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _resolve_download_dir() -> Path:
        env_dir = os.environ.get("FMU_DOWNLOAD_DIR", "").strip()
        if env_dir:
            p = Path(env_dir).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            return p
        prefs_path = Path.home() / "Library" / "Application Support" / "Google" / "Chrome" / "Default" / "Preferences"
        try:
            if prefs_path.is_file():
                prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                default_dir = str(((prefs.get("download") or {}).get("default_directory")) or "").strip()
                if default_dir:
                    cand = Path(default_dir).expanduser()
                    if cand.is_dir():
                        return cand
        except (OSError, json.JSONDecodeError):
            pass
        fallback = Path.home() / "Downloads"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    @staticmethod
    def _sanitize_download_filename(raw_name: str) -> str:
        base = os.path.basename(str(raw_name or "").replace("\\", "/")).strip()
        base = re.sub(r"[\x00-\x1f\x7f]+", "", base)
        if not base or base in (".", ".."):
            return "download"
        return base

    def _handle_save_agent_download(self, conn: socket.socket, msg: dict[str, Any]) -> None:
        req_id = msg.get("reqId")
        max_bytes = 50 * 1024 * 1024
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        try:
            b64 = msg.get("dataBase64")
            if not isinstance(b64, str):
                raise ValueError("missing dataBase64")
            raw = base64.b64decode(b64.encode("ascii"), validate=False)
            if len(raw) > max_bytes:
                raise ValueError(f"download exceeds {max_bytes} byte limit")
            dl_dir = self._resolve_download_dir()
            name = self._sanitize_download_filename(str(msg.get("filename") or "download"))
            stem, suffix = os.path.splitext(name)
            dest: Path | None = None
            for idx in range(1000):
                cand_name = name if idx == 0 else f"{stem} ({idx}){suffix}"
                cand = dl_dir / cand_name
                try:
                    fd = os.open(str(cand), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    try:
                        self._write_all(fd, raw)
                    finally:
                        os.close(fd)
                    dest = cand
                    break
                except FileExistsError:
                    continue
            if dest is None:
                raise OSError("could not allocate unique download filename")
            rec = {
                "path": str(dest),
                "filename": dest.name,
                "url": str(msg.get("url") or ""),
                "tabId": msg.get("tabId"),
                "bytes": len(raw),
                "savedAt": time.time(),
            }
            with self._downloads_lock:
                self.recent_downloads.append(rec)
                if len(self.recent_downloads) > 20:
                    del self.recent_downloads[:-20]
            ack = {
                "type": "saveAgentDownloadAck",
                "reqId": req_id,
                "ok": True,
                "path": str(dest),
                "filename": dest.name,
                "bytes": len(raw),
            }
        except Exception as exc:
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1)
        except OSError:
            pass

    @staticmethod
    def _write_all(fd: int, data: bytes) -> None:
        view = memoryview(data)
        total = 0
        while total < len(view):
            written = os.write(fd, view[total:])
            if written <= 0:
                raise OSError("short write while saving download")
            total += written

    def _cleanup_abandoned_download_transfers(self, conn: socket.socket) -> None:
        with self._downloads_lock:
            stale = [tid for tid, tr in self._download_transfers.items() if tr.get("conn") is conn]
            dropped = [self._download_transfers.pop(tid) for tid in stale]
        for tr in dropped:
            fd = tr.get("fd")
            if isinstance(fd, int):
                try:
                    os.close(fd)
                except OSError:
                    pass
            tmp_path = tr.get("tmp_path")
            if isinstance(tmp_path, Path):
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _handle_save_agent_download_start(self, conn: socket.socket, msg: dict[str, Any]) -> None:
        req_id = msg.get("reqId")
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        try:
            dl_dir = self._resolve_download_dir()
            name = self._sanitize_download_filename(str(msg.get("filename") or "download"))
            with self._downloads_lock:
                tid = f"dl-{self._next_transfer_id}"
                self._next_transfer_id += 1
            tmp_path = dl_dir / f".fmu-{os.getpid()}-{tid}-{int(time.time() * 1000)}.part"
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            tr = {
                "conn": conn,
                "fd": fd,
                "tmp_path": tmp_path,
                "dl_dir": dl_dir,
                "filename": name,
                "url": str(msg.get("url") or ""),
                "tabId": msg.get("tabId"),
                "bytes": 0,
                "max_bytes": 2 * 1024 * 1024 * 1024,
            }
            with self._downloads_lock:
                self._download_transfers[tid] = tr
            ack = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": True, "transferId": tid}
        except Exception as exc:
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1)
        except OSError:
            pass

    def _handle_save_agent_download_chunk(self, conn: socket.socket, msg: dict[str, Any]) -> None:
        req_id = msg.get("reqId")
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        tid = str(msg.get("transferId") or "")
        try:
            with self._downloads_lock:
                tr = self._download_transfers.get(tid)
            if not tr:
                raise ValueError(f"unknown download transferId: {tid}")
            b64 = msg.get("dataBase64")
            if not isinstance(b64, str):
                raise ValueError("missing dataBase64")
            raw = base64.b64decode(b64.encode("ascii"), validate=False) if b64 else b""
            if tr["bytes"] + len(raw) > tr["max_bytes"]:
                raise ValueError(f"download exceeds {tr['max_bytes']} byte limit")
            if raw:
                self._write_all(tr["fd"], raw)
                tr["bytes"] += len(raw)
            ack = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": True, "bytes": tr["bytes"]}
        except Exception as exc:
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1)
        except OSError:
            pass

    def _handle_save_agent_download_end(self, conn: socket.socket, msg: dict[str, Any]) -> None:
        req_id = msg.get("reqId")
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        tid = str(msg.get("transferId") or "")
        abort = bool(msg.get("abort"))
        with self._downloads_lock:
            tr = self._download_transfers.pop(tid, None)
        try:
            if not tr:
                raise ValueError(f"unknown download transferId: {tid}")
            fd = tr.get("fd")
            tmp_path: Path = tr["tmp_path"]
            try:
                if isinstance(fd, int):
                    os.close(fd)
            finally:
                tr["fd"] = None
            if abort:
                tmp_path.unlink(missing_ok=True)
                ack = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": True, "aborted": True}
            else:
                dl_dir: Path = tr["dl_dir"]
                name: str = tr["filename"]
                stem, suffix = os.path.splitext(name)
                dest: Path | None = None
                for idx in range(1000):
                    cand_name = name if idx == 0 else f"{stem} ({idx}){suffix}"
                    cand = dl_dir / cand_name
                    try:
                        os.link(str(tmp_path), str(cand))
                        tmp_path.unlink(missing_ok=True)
                        dest = cand
                        break
                    except FileExistsError:
                        continue
                if dest is None:
                    tmp_path.unlink(missing_ok=True)
                    raise OSError("could not allocate unique download filename")
                rec = {
                    "path": str(dest),
                    "filename": dest.name,
                    "url": tr["url"],
                    "tabId": tr["tabId"],
                    "bytes": tr["bytes"],
                    "savedAt": time.time(),
                }
                with self._downloads_lock:
                    self.recent_downloads.append(rec)
                    if len(self.recent_downloads) > 20:
                        del self.recent_downloads[:-20]
                ack = {
                    "type": "saveAgentDownloadAck",
                    "reqId": req_id,
                    "ok": True,
                    "path": str(dest),
                    "filename": dest.name,
                    "bytes": tr["bytes"],
                }
        except Exception as exc:
            if tr and isinstance(tr.get("tmp_path"), Path):
                try:
                    tr["tmp_path"].unlink(missing_ok=True)
                except OSError:
                    pass
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1)
        except OSError:
            pass

    def call_rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 10.0,
        *,
        check_stopped: bool = True,
    ) -> Any:
        with self._client_lock:
            sock = self._client_sock
        if sock is None:
            raise ConnectionError("No MV3 extension connected to WebSocket bridge")
        with self._pending_lock:
            req_id = self._next_req_id
            self._next_req_id += 1
            ev = threading.Event()
            box: list[Any] = []
            self._pending[req_id] = (ev, box)
        payload = json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        try:
            self._send_ws_frame(sock, payload, opcode=0x1)
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise ConnectionError(f"Failed sending to extension bridge: {exc}") from exc
        deadline = time.monotonic() + timeout
        while True:
            if check_stopped and _call_is_user_stopped():
                with self._pending_lock:
                    self._pending.pop(req_id, None)
                raise RuntimeError(USER_STOPPED_ERROR)
            rem = deadline - time.monotonic()
            if rem <= 0:
                with self._pending_lock:
                    self._pending.pop(req_id, None)
                raise TimeoutError(f"Extension bridge RPC '{method}' timed out after {timeout}s")
            if ev.wait(timeout=min(0.05, rem)):
                break
        if len(box) >= 2 and box[1]:
            raise RuntimeError(str(box[1]))
        return box[0] if box else None

    def subscribe_cdp_events(
        self, tab_id: int, callback: Callable[[str, dict[str, Any]], None]
    ) -> None:
        tid = int(tab_id)
        with self._cdp_listeners_lock:
            lst = self._cdp_listeners.setdefault(tid, [])
            if callback not in lst:
                lst.append(callback)

    def unsubscribe_cdp_events(
        self, tab_id: int, callback: Callable[[str, dict[str, Any]], None]
    ) -> None:
        tid = int(tab_id)
        with self._cdp_listeners_lock:
            lst = self._cdp_listeners.get(tid)
            if not lst:
                return
            try:
                lst.remove(callback)
            except ValueError:
                pass
            if not lst:
                self._cdp_listeners.pop(tid, None)

    def shutdown(self) -> None:
        self._stopped = True
        with self._client_lock:
            if self._client_sock is not None:
                try:
                    self._client_sock.close()
                except OSError:
                    pass
                self._client_sock = None
        if self._srv_sock is not None:
            try:
                self._srv_sock.close()
            except OSError:
                pass
            self._srv_sock = None


class _ExtensionCdpAdapter:
    def __init__(self, bridge: ExtensionWebSocketBridge, chrome_tab_id: int) -> None:
        self._bridge = bridge
        self.chrome_tab_id = chrome_tab_id

    def send(self, method: str, params: dict[str, Any] | None = None) -> Any:
        cmd_params = params or {}
        rpc_timeout = 20.0 if method == "Page.captureScreenshot" else 10.0
        return self._bridge.call_rpc(
            "cdp",
            {
                "tabId": self.chrome_tab_id,
                "method": method,
                "cdpMethod": method,
                "commandParams": cmd_params,
                "cdpParams": cmd_params,
            },
            timeout=rpc_timeout,
        )


class _ExtensionPageAdapter:
    def __init__(
        self,
        bridge: ExtensionWebSocketBridge,
        chrome_tab_id: int,
        initial_url: str = "about:blank",
        initial_title: str = "",
        window_id: int | None = None,
        on_preview: Callable[[dict[str, Any], str], None] | None = None,
    ) -> None:
        self._bridge = bridge
        self.chrome_tab_id = chrome_tab_id
        self.url = initial_url
        self.title = initial_title
        self.window_id = window_id
        self._on_preview = on_preview
        self._closed = False

    def is_closed(self) -> bool:
        return self._closed or not self._bridge.is_connected()

    def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 15000) -> dict[str, Any]:
        res = self._bridge.call_rpc(
            "navigate",
            {
                "tabId": self.chrome_tab_id,
                "url": url,
                "timeoutMs": timeout,
                "skipPreview": not _preview_enabled(),
            },
            timeout=max(5.0, timeout / 1000.0 + 2.0),
        )
        if isinstance(res, dict) and res.get("url"):
            self.url = str(res["url"])
        else:
            self.url = url
        if isinstance(res, dict) and "title" in res:
            self.title = str(res.get("title") or "")
        if isinstance(res, dict) and isinstance(res.get("preview"), dict) and self._on_preview is not None:
            try:
                self._on_preview(res["preview"], self.url)
            except _BROWSER_OPS_ERRORS:
                pass
        return res or {"url": self.url}

    def _upload_files_http_stream(
        self,
        selector: str,
        file_list: list[str],
    ) -> dict[str, Any] | None:
        """Stream local files via one-time loopback HTTP directly into Chromium BlobStorage (zero base64)."""
        paths = [Path(str(f)).expanduser() for f in file_list]
        missing = next((p for p in paths if not p.is_file()), None)
        if missing is not None:
            raise RuntimeError(f"upload failed: file not found: {missing}")
        tokens: list[str] = []
        specs: list[dict[str, Any]] = []
        total_bytes = 0
        try:
            for p in paths:
                size = p.stat().st_size
                total_bytes += size
                mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                tok, url = self._bridge.register_upload_stream(p, mime)
                tokens.append(tok)
                specs.append({"url": url, "name": p.name, "type": mime, "size": size})
            stream_timeout = max(15.0, (total_bytes / (20 * 1024 * 1024)) + 15.0)
            try:
                res = self._bridge.call_rpc(
                    "uploadFilesStream",
                    {
                        "tabId": self.chrome_tab_id,
                        "selector": selector,
                        "files": specs,
                    },
                    timeout=stream_timeout,
                )
            except (TimeoutError, RuntimeError) as exc:
                msg = str(exc)
                if "No <input type=\"file\">" in msg or "refusing to fall back" in msg:
                    raise
                return None
            if isinstance(res, dict) and res.get("ok"):
                return res
            if isinstance(res, dict) and res.get("unsupported"):
                return None
            raise RuntimeError(f"Streaming upload failed for {selector}: {(res or {}).get('error') or res}")
        finally:
            for tok in tokens:
                self._bridge.unregister_upload_stream(tok)

    def _upload_files_chunked(
        self,
        selector: str,
        file_list: list[str],
        max_total_bytes: int | None = None,
    ) -> dict[str, Any]:
        paths = [Path(str(f)).expanduser() for f in file_list]
        missing = next((p for p in paths if not p.is_file()), None)
        if missing is not None:
            raise RuntimeError(f"upload failed: file not found: {missing}")
        total_bytes = sum(p.stat().st_size for p in paths)
        max_chunked = MAX_CHUNKED_UPLOAD_BYTES if max_total_bytes is None else max_total_bytes
        if max_chunked is None:
            env_cap = os.environ.get("FMU_MAX_CHUNKED_UPLOAD_BYTES", "").strip()
            if env_cap:
                try:
                    parsed_cap = int(env_cap)
                    if parsed_cap > 0:
                        max_chunked = parsed_cap
                except ValueError:
                    pass
        if max_chunked is not None and total_bytes > max_chunked:
            raise RuntimeError(
                f"upload failed: {total_bytes / 1048576:.1f} MB across {len(paths)} file(s) exceeds the "
                f"{max_chunked / 1048576:.0f} MB chunked cap; upload in smaller batches or "
                'enable "Allow access to file URLs" for the fmu extension in chrome://extensions'
            )
        upload_id = f"up-{int(time.time() * 1000)}-{id(paths) & 0xFFFF:x}"
        chunk_size = UPLOAD_CHUNK_BYTES
        self._bridge.call_rpc(
            "uploadFileChunk",
            {"tabId": self.chrome_tab_id, "uploadId": upload_id, "stage": "begin"},
            timeout=10.0,
        )
        try:
            for p in paths:
                mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                self._bridge.call_rpc(
                    "uploadFileChunk",
                    {
                        "tabId": self.chrome_tab_id,
                        "uploadId": upload_id,
                        "stage": "fileStart",
                        "name": p.name,
                        "type": mime,
                    },
                    timeout=10.0,
                )
                with p.open("rb") as fp:
                    while True:
                        raw_chunk = fp.read(chunk_size)
                        if not raw_chunk:
                            break
                        self._bridge.call_rpc(
                            "uploadFileChunk",
                            {
                                "tabId": self.chrome_tab_id,
                                "uploadId": upload_id,
                                "stage": "chunk",
                                "dataB64": base64.b64encode(raw_chunk).decode("ascii"),
                            },
                            timeout=20.0,
                        )
            res = self._bridge.call_rpc(
                "uploadFileChunk",
                {
                    "tabId": self.chrome_tab_id,
                    "uploadId": upload_id,
                    "stage": "commit",
                    "selector": selector,
                },
                timeout=max(20.0, (total_bytes / (30 * 1024 * 1024)) + 20.0),
            )
            return res if isinstance(res, dict) else {"ok": True}
        except Exception:
            try:
                self._bridge.call_rpc(
                    "uploadFileChunk",
                    {"tabId": self.chrome_tab_id, "uploadId": upload_id, "stage": "abort"},
                    timeout=5.0,
                    check_stopped=False,
                )
            except (ConnectionError, TimeoutError, RuntimeError):
                pass
            raise

    def set_input_files(self, selector: str, files: str | list[str]) -> dict[str, Any]:
        file_list = [
            os.path.abspath(os.path.expanduser(str(f)))
            for f in ([files] if isinstance(files, (str, Path)) else list(files))
        ]
        bridge_file_access = self._bridge.allow_file_scheme_access
        inline_files: list[dict[str, str]] = []
        inline_skipped = ""
        if bridge_file_access is not True:
            inline_files, inline_skipped = _call_build_inline_files_payload(file_list)
        rpc_params: dict[str, Any] = {
            "tabId": self.chrome_tab_id,
            "selector": selector,
            "files": file_list,
        }
        if inline_files:
            rpc_params["inlineFiles"] = inline_files
        if inline_skipped:
            rpc_params["inlineSkipped"] = inline_skipped
        try:
            res = self._bridge.call_rpc(
                "setInputFiles",
                rpc_params,
                timeout=30.0,
            )
            return res if isinstance(res, dict) else {"ok": True}
        except Exception as exc:
            err_msg = str(exc)
            if "Allow access to file URLs" in err_msg:
                paths = [Path(f) for f in file_list]
                missing = next((p for p in paths if not p.is_file()), None)
                if missing is not None:
                    if "file not found:" not in err_msg:
                        raise RuntimeError(
                            f"{err_msg}, or fix the inline fallback: file not found: {missing}"
                        ) from exc
                    raise
                if not inline_files:
                    stream_res = self._upload_files_http_stream(selector, file_list)
                    if stream_res is not None:
                        return stream_res
                    return self._upload_files_chunked(selector, file_list)
            raise

    def evaluate(self, expression: str, arg: Any = None) -> Any:
        expr_str = expression.strip()
        if expr_str == IN_PAGE_RUNTIME_JS.strip():
            return self._bridge.call_rpc(
                "evaluate",
                {"tabId": self.chrome_tab_id, "expression": expr_str, "runtimeInit": True},
            )
        if "window.__fmu.executeBatch" in expr_str and isinstance(arg, dict):
            batch_arg = dict(arg)
            if not _preview_enabled():
                batch_arg["skipPreview"] = True
            step_wait_s = 0.0
            norm_steps: list[Any] = []
            for st in batch_arg.get("steps") or []:
                if isinstance(st, dict):
                    st_norm = normalize_step_dict(st)
                    sop = str(st_norm.get("op") or st_norm.get("action") or "").lower()
                    if sop in ("waitfor", "wait_for", "waituntil"):
                        step_wait_s += max(
                            0.2,
                            float(st_norm.get("timeoutMs") or st_norm.get("timeout") or st_norm.get("ms") or 5000) / 1000.0,
                        )
                    elif sop in ("wait", "sleep", "delay", "settle"):
                        step_wait_s += max(0.0, float(st_norm.get("ms") or 30) / 1000.0)
                    raw_files = st_norm.get("files") or (st_norm.get("value") if sop == "upload" else None)
                    if (
                        raw_files
                        and "inlineFiles" not in st_norm
                        and not batch_arg.get("skipSnapshot")
                        and self._bridge.allow_file_scheme_access is not True
                    ):
                        flist = [
                            os.path.abspath(os.path.expanduser(str(f)))
                            for f in ([raw_files] if isinstance(raw_files, (str, Path)) else list(raw_files))
                        ]
                        inline_f, inline_skipped = _call_build_inline_files_payload(flist)
                        if inline_f:
                            st_norm = {**st_norm, "inlineFiles": inline_f}
                        elif inline_skipped:
                            st_norm = {**st_norm, "inlineSkipped": inline_skipped}
                    norm_steps.append(st_norm)
                else:
                    norm_steps.append(st)
            if norm_steps:
                batch_arg["steps"] = norm_steps
            rpc_timeout = max(18.0, step_wait_s + 12.0)
            rpc_payload: dict[str, Any] = {
                **batch_arg,
                "tabId": self.chrome_tab_id,
                "runtimeVersion": _FMU_RUNTIME_VERSION,
            }
            if self._bridge._sent_runtime_version != _FMU_RUNTIME_VERSION:
                rpc_payload["runtimeJs"] = IN_PAGE_RUNTIME_JS
            try:
                res = self._bridge.call_rpc("executeBatch", rpc_payload, timeout=rpc_timeout)
                self._bridge._sent_runtime_version = _FMU_RUNTIME_VERSION
            except Exception as exc:
                if "No runtimeJs available" in str(exc):
                    self._bridge._sent_runtime_version = ""
                    rpc_payload["runtimeJs"] = IN_PAGE_RUNTIME_JS
                    res = self._bridge.call_rpc("executeBatch", rpc_payload, timeout=rpc_timeout)
                    self._bridge._sent_runtime_version = _FMU_RUNTIME_VERSION
                else:
                    raise
            if isinstance(res, dict):
                if not batch_arg.get("skipSnapshot"):
                    escs = res.get("escalations")
                    if isinstance(escs, list) and escs:
                        steps_for_esc = batch_arg.get("steps") or []
                        did_host_upload = False
                        for esc in escs:
                            if (
                                not isinstance(esc, dict)
                                or esc.get("reason") != "file_input"
                                or esc.get("handled")
                                or not esc.get("needsHostUpload")
                            ):
                                continue
                            esc_uid = str(esc.get("uid") or "").strip()
                            step_idx = int(esc.get("step") or 1) - 1
                            step_obj = (
                                steps_for_esc[step_idx]
                                if 0 <= step_idx < len(steps_for_esc) and isinstance(steps_for_esc[step_idx], dict)
                                else {}
                            )
                            raw_files = step_obj.get("files") or step_obj.get("value")
                            if esc_uid and raw_files:
                                flist = [
                                    os.path.abspath(os.path.expanduser(str(f)))
                                    for f in ([raw_files] if isinstance(raw_files, (str, Path)) else list(raw_files))
                                ]
                                sel = f'[data-fmu-upload-uid="{esc_uid}"]'
                                try:
                                    self.set_input_files(sel, flist)
                                    esc["handled"] = True
                                    did_host_upload = True
                                except Exception as up_exc:
                                    esc["handled"] = True
                                    errs_list = list(res.get("errors") or [])
                                    errs_list.append(str(up_exc))
                                    res["errors"] = errs_list
                        if did_host_upload:
                            try:
                                refresh_opts = {
                                    "agent": batch_arg.get("agent") or "default",
                                    "query": batch_arg.get("query") or "",
                                    "fullTable": bool(batch_arg.get("fullTable")),
                                    "fullPage": bool(batch_arg.get("fullPage")),
                                    "useDiff": bool(res.get("useDiff")),
                                }
                                refreshed = self._bridge.call_rpc(
                                    "evaluate",
                                    {
                                        "tabId": self.chrome_tab_id,
                                        "expression": "opts => window.__fmu && window.__fmu.refreshAfterOcr ? window.__fmu.refreshAfterOcr(opts) : null",
                                        "arg": refresh_opts,
                                    },
                                    timeout=10.0,
                                )
                                if isinstance(refreshed, dict):
                                    for k in ("crc", "seq", "count", "lines"):
                                        if k in refreshed and refreshed[k] is not None:
                                            res[k] = refreshed[k]
                            except _BROWSER_OPS_ERRORS:
                                pass
                if res.get("url"):
                    self.url = str(res["url"])
                if "title" in res:
                    self.title = str(res.get("title") or "")
                if isinstance(res.get("preview"), dict) and self._on_preview is not None:
                    try:
                        self._on_preview(res["preview"], self.url)
                    except _BROWSER_OPS_ERRORS:
                        pass
            return res
        return self._bridge.call_rpc(
            "evaluate",
            {"tabId": self.chrome_tab_id, "expression": expr_str, "arg": arg},
        )

    def close(self, *, force: bool = False) -> dict[str, Any]:
        if not self._closed:
            self._closed = True
            try:
                params: dict[str, Any] = {"tabId": self.chrome_tab_id}
                if force:
                    params["force"] = True
                res = self._bridge.call_rpc("closeTab", params, timeout=4.0)
                return res if isinstance(res, dict) else {"closed": True}
            except _BROWSER_OPS_ERRORS:
                pass
        return {"closed": False}
