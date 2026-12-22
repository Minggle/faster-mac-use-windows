# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
# Integrates with jackwener/OpenCLI (Apache-2.0) via its standard OPENCLI_CDP_ENDPOINT contract.
"""Localhost CDP WebSocket relay backed by FMU's existing MV3 Chrome extension.

Exposes a standard Chrome DevTools Protocol (CDP) JSON-RPC 2.0 WebSocket on
``ws://127.0.0.1:<ephemeral_port>/cdp`` backed by FMU's already-connected MV3
extension (zero second extension, zero daemon, zero focus steal, zero Chrome 144
modal popups). Pure-public commands never connect, so zero tabs are created;
authenticated commands lazily allocate one ephemeral background ``Agent`` tab
and automatically close it on teardown.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import glob
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
from typing import Any

from fmu.ext_bridge import _WS_GUID, ExtensionWebSocketBridge

_OPENCLI_NO_FORMAT_SUBCOMMANDS = frozenset(
    {
        "doctor",
        "daemon",
        "explore",
        "setup",
        "install",
        "update",
        "help",
        "version",
        "validate",
    }
)


def _encode_ws_frame(payload: bytes, opcode: int = 0x1) -> bytes:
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
    return bytes(header) + payload


def _read_ws_message(sock: socket.socket, send_fn: Any) -> tuple[int, bytes]:
    msg_opcode: int | None = None
    fragments: list[bytes] = []
    total_len = 0
    max_bytes = ExtensionWebSocketBridge.MAX_WS_FRAME_BYTES
    while True:
        hdr = ExtensionWebSocketBridge._recv_exact(sock, 2)
        fin = (hdr[0] & 0x80) != 0
        opcode = hdr[0] & 0x0F
        masked = (hdr[1] & 0x80) != 0
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", ExtensionWebSocketBridge._recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", ExtensionWebSocketBridge._recv_exact(sock, 8))[0]
        if length > max_bytes:
            raise ValueError(f"CDP WebSocket frame too large: {length} bytes")
        mask_key = ExtensionWebSocketBridge._recv_exact(sock, 4) if masked else b""
        payload = ExtensionWebSocketBridge._recv_exact(sock, length) if length > 0 else b""
        if masked and mask_key and length > 0:
            payload = ExtensionWebSocketBridge._unmask_ws_payload(payload, mask_key)
        if opcode >= 0x8:
            if opcode == 0x8:
                return 0x8, b""
            if opcode == 0x9:
                send_fn(payload, 0xA)
            continue
        if opcode in (0x1, 0x2):
            if fin and not fragments:
                return opcode, payload
            msg_opcode = opcode
            fragments = [payload]
            total_len = len(payload)
            if total_len > max_bytes:
                raise ValueError(f"CDP WebSocket message too large: {total_len} bytes")
            if fin:
                return msg_opcode, b"".join(fragments)
        elif opcode == 0x0:
            total_len += len(payload)
            if total_len > max_bytes:
                raise ValueError(f"CDP WebSocket message too large: {total_len} bytes")
            fragments.append(payload)
            if fin:
                return (msg_opcode if msg_opcode is not None else 0x1), b"".join(fragments)


class FmuCdpRelayServer:
    """Ephemeral localhost CDP server proxying commands/events through FMU's MV3 bridge."""

    def __init__(
        self,
        bridge: Any,
        *,
        tab_id: int | None = None,
        keep_tab: bool = False,
        session_name: str = "Agent",
        owner: str = "opencli",
        cdp_timeout: float = 35.0,
    ) -> None:
        self._bridge = bridge
        self._explicit_tab_id = int(tab_id) if tab_id is not None else None
        self._tab_id: int | None = self._explicit_tab_id
        self._created_tab = False
        self._subscribed = False
        self._keep_tab = bool(keep_tab)
        self._session_name = str(session_name or "Agent")
        self._owner = str(owner or "opencli")
        self._cdp_timeout = max(5.0, float(cdp_timeout))
        self._session_token = secrets.token_hex(6)
        self._srv_sock: socket.socket | None = None
        self.port: int = 0
        self._stopped = False
        self._tab_lock = threading.Lock()
        self._clients_lock = threading.Lock()
        self._clients: set[socket.socket] = set()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="fmu-cdp-rpc")

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/cdp"

    @property
    def tab_id(self) -> int | None:
        return self._tab_id

    @property
    def tab_created(self) -> bool:
        return self._created_tab

    def start(self) -> FmuCdpRelayServer:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        self._srv_sock = srv
        self.port = int(srv.getsockname()[1])
        threading.Thread(target=self._accept_loop, name="fmu-cdp-relay", daemon=True).start()
        return self

    def __enter__(self) -> FmuCdpRelayServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _ensure_tab(self) -> int:
        with self._tab_lock:
            if self._tab_id is not None and self._subscribed:
                return self._tab_id
            if not self._bridge.is_connected():
                if hasattr(self._bridge, "wait_connected_if_cold"):
                    self._bridge.wait_connected_if_cold(fallback_timeout=2.0)
                else:
                    self._bridge.wait_connected(timeout=2.0)
            if not self._bridge.is_connected():
                raise RuntimeError(
                    "FMU MV3 Chrome extension is not connected. Open Chrome with the FMU extension active."
                )
            if self._tab_id is None:
                res = self._bridge.call_rpc(
                    "createBrowserTab",
                    {
                        "url": "about:blank",
                        "sessionId": f"opencli-{self._session_token}",
                        "sessionName": self._session_name,
                        "owner": self._owner,
                        "agent": "opencli",
                        "ephemeral": not self._keep_tab,
                        "recycle": False,
                        "skipPreview": True,
                    },
                    timeout=15.0,
                )
                if not isinstance(res, dict) or res.get("tabId") is None:
                    raise RuntimeError(f"FMU failed to allocate background tab for CDP relay: {res!r}")
                self._tab_id = int(res["tabId"])
                self._created_tab = True
            if not self._subscribed:
                self._bridge.call_rpc("cdpSubscribe", {"tabId": self._tab_id}, timeout=8.0)
                self._subscribed = True
            return self._tab_id

    def _accept_loop(self) -> None:
        while not self._stopped and self._srv_sock is not None:
            try:
                conn, _ = self._srv_sock.accept()
            except OSError:
                break
            threading.Thread(
                target=self._handle_client, args=(conn,), name="fmu-cdp-client", daemon=True
            ).start()

    def _handle_http_discovery(self, conn: socket.socket, path: str) -> None:
        if path in ("/json/version", "/json/version/"):
            body = json.dumps(
                {
                    "Browser": "FMU-MV3-CDP-Relay/1.0",
                    "Protocol-Version": "1.3",
                    "webSocketDebuggerUrl": self.ws_url,
                }
            ).encode("utf-8")
        elif path in ("/json", "/json/", "/json/list", "/json/list/"):
            body = json.dumps(
                [
                    {
                        "id": f"fmu-{self._session_token}",
                        "type": "page",
                        "title": "FMU CDP Relay",
                        "url": "about:blank",
                        "webSocketDebuggerUrl": self.ws_url,
                    }
                ]
            ).encode("utf-8")
        else:
            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        hdr = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(hdr + body)

    def _handle_client(self, conn: socket.socket) -> None:
        send_lock = threading.Lock()
        client_closed = threading.Event()
        registered_tab: int | None = None

        def send_frame(payload: bytes, opcode: int = 0x1) -> None:
            if client_closed.is_set():
                return
            frame = _encode_ws_frame(payload, opcode=opcode)
            with send_lock:
                if client_closed.is_set():
                    return
                try:
                    conn.sendall(frame)
                except OSError:
                    client_closed.set()

        def send_json(obj: dict[str, Any]) -> None:
            send_frame(json.dumps(obj, ensure_ascii=False).encode("utf-8"), opcode=0x1)

        def on_cdp_event(method: str, params: dict[str, Any]) -> None:
            if not client_closed.is_set():
                send_json({"method": method, "params": params})

        with self._clients_lock:
            self._clients.add(conn)
        try:
            conn.settimeout(5.0)
            req_buf = b""
            while b"\r\n\r\n" not in req_buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req_buf += chunk
                if len(req_buf) > 32768:
                    return
            header_text = req_buf.split(b"\r\n\r\n", 1)[0].decode("latin-1", errors="replace")
            lines = header_text.split("\r\n")
            req_parts = lines[0].split(" ") if lines else []
            req_path = req_parts[1].split("?", 1)[0] if len(req_parts) >= 2 else "/"
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            ws_key = headers.get("sec-websocket-key")
            if not ws_key:
                self._handle_http_discovery(conn, req_path)
                return

            try:
                tab_id = self._ensure_tab()
            except Exception as exc:
                err_body = str(exc).encode("utf-8", errors="replace")
                conn.sendall(
                    (
                        "HTTP/1.1 503 Service Unavailable\r\n"
                        "Content-Type: text/plain; charset=utf-8\r\n"
                        f"Content-Length: {len(err_body)}\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("ascii")
                    + err_body
                )
                return

            accept_val = base64.b64encode(
                hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept_val}\r\n\r\n"
                ).encode("ascii")
            )
            conn.settimeout(None)

            registered_tab = tab_id
            self._bridge.subscribe_cdp_events(tab_id, on_cdp_event)

            def dispatch_rpc(req_id: Any, cdp_method: str, cdp_params: dict[str, Any]) -> None:
                try:
                    res = self._bridge.call_rpc(
                        "cdp",
                        {
                            "tabId": tab_id,
                            "cdpMethod": cdp_method,
                            "cdpParams": cdp_params,
                        },
                        timeout=self._cdp_timeout,
                    )
                    send_json({"id": req_id, "result": res if res is not None else {}})
                except Exception as exc:
                    send_json({"id": req_id, "error": {"code": -32000, "message": str(exc)}})

            while not self._stopped and not client_closed.is_set():
                opcode, data = _read_ws_message(conn, send_frame)
                if opcode == 0x8:
                    send_frame(b"", opcode=0x8)
                    break
                if opcode != 0x1:
                    continue
                try:
                    msg = json.loads(data.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                req_id = msg.get("id")
                cdp_method = msg.get("method")
                if req_id is None or not isinstance(cdp_method, str):
                    continue
                cdp_params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                self._executor.submit(dispatch_rpc, req_id, cdp_method, cdp_params)
        except (OSError, ConnectionError, ValueError):
            pass
        finally:
            client_closed.set()
            if registered_tab is not None:
                self._bridge.unsubscribe_cdp_events(registered_tab, on_cdp_event)
            with self._clients_lock:
                self._clients.discard(conn)
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stopped = True
        if self._srv_sock is not None:
            try:
                self._srv_sock.close()
            except OSError:
                pass
            self._srv_sock = None
        with self._clients_lock:
            conns = list(self._clients)
            self._clients.clear()
        for c in conns:
            try:
                c.close()
            except OSError:
                pass
        self._executor.shutdown(wait=False, cancel_futures=True)
        with self._tab_lock:
            tid = self._tab_id
            created = self._created_tab
            subscribed = self._subscribed
            self._subscribed = False
        if tid is not None and self._bridge is not None and self._bridge.is_connected():
            if subscribed:
                try:
                    self._bridge.call_rpc("cdpUnsubscribe", {"tabId": tid}, timeout=3.0, check_stopped=False)
                except (ConnectionError, TimeoutError, RuntimeError):
                    pass
            if created and not self._keep_tab:
                try:
                    self._bridge.call_rpc("closeTab", {"tabId": tid, "force": True}, timeout=5.0, check_stopped=False)
                except (ConnectionError, TimeoutError, RuntimeError):
                    pass


def _build_node_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for cand in ("/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.npm-global/bin")):
        if os.path.isdir(cand) and cand not in path_parts:
            path_parts.append(cand)
    env["PATH"] = os.pathsep.join(path_parts)
    env["NO_COLOR"] = "1"
    if extra:
        env.update(extra)
    return env


def resolve_opencli_command(env: dict[str, str] | None = None) -> list[str]:
    search_path = (env or _build_node_env()).get("PATH")
    override = os.environ.get("FMU_OPENCLI_BIN", "").strip()
    if override:
        return [override]
    opencli_bin = shutil.which("opencli", path=search_path)
    if opencli_bin:
        return [opencli_bin]
    # Reuse the newest cached npx binary directly to avoid ~8-10s npm registry startup overhead.
    cached = sorted(
        glob.glob(str(Path.home() / ".npm" / "_npx" / "*" / "node_modules" / ".bin" / "opencli")),
        key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0.0,
        reverse=True,
    )
    for cand in cached:
        if os.access(cand, os.X_OK):
            return [cand]
    npx_bin = shutil.which("npx", path=search_path)
    if npx_bin:
        return [npx_bin, "--yes", "@jackwener/opencli"]
    raise FileNotFoundError(
        "Neither 'opencli' nor 'npx' found in PATH. Install Node.js or run: npm i -g @jackwener/opencli"
    )


def _should_inject_json_format(args: list[str], *, raw: bool) -> bool:
    if raw or not args:
        return False
    first = args[0]
    if first.startswith("-") or first in _OPENCLI_NO_FORMAT_SUBCOMMANDS:
        return False
    if len(args) == 1 and first != "list":
        return False
    for tok in args:
        if tok in ("-f", "--format", "-h", "--help", "-V", "--version"):
            return False
        if tok.startswith("--format="):
            return False
    return True


def _try_parse_json(text: str) -> tuple[bool, Any]:
    s = text.strip()
    if not s:
        return False, None
    try:
        return True, json.loads(s)
    except ValueError:
        pass
    # Handle cases where npx/opencli prints leading banner lines before JSON payload
    for idx, ch in enumerate(s):
        if ch in "[{":
            try:
                return True, json.loads(s[idx:])
            except ValueError:
                break
    return False, None


def run_opencli(
    args: list[str],
    *,
    bridge: Any | None = None,
    timeout: float = 60.0,
    tab_id: int | None = None,
    keep_tab: bool = False,
    raw: bool = False,
    session_name: str = "Agent",
) -> dict[str, Any]:
    """Execute an OpenCLI command routed through FMU's MV3 extension via OPENCLI_CDP_ENDPOINT."""
    cli_args = [str(a) for a in args if a is not None]
    if not cli_args:
        return {"ok": False, "error": "opencli requires arguments (e.g. 'bilibili creator-stats' or 'list')"}

    t0 = time.perf_counter()
    env = _build_node_env()
    try:
        base_cmd = resolve_opencli_command(env)
    except FileNotFoundError as exc:
        return {"ok": False, "args": cli_args, "error": str(exc), "ms": 0.0, "tab_used": False}

    cmd_args = list(cli_args)
    if _should_inject_json_format(cmd_args, raw=raw):
        cmd_args.extend(["-f", "json"])
    full_cmd = base_cmd + cmd_args

    relay: FmuCdpRelayServer | None = None
    try:
        if bridge is not None:
            relay = FmuCdpRelayServer(
                bridge,
                tab_id=tab_id,
                keep_tab=keep_tab,
                session_name=session_name,
                cdp_timeout=min(max(15.0, float(timeout)), 90.0),
            ).start()
            env["OPENCLI_CDP_ENDPOINT"] = relay.ws_url

        proc = subprocess.run(
            full_cmd,
            capture_output=True,
            text=True,
            timeout=float(timeout),
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        stdout = proc.stdout or ""
        stderr = (proc.stderr or "").strip()
        parsed_ok, parsed_val = (False, None) if raw else _try_parse_json(stdout)
        tab_used = bool(relay and (relay.tab_created or tab_id is not None))
        out: dict[str, Any] = {
            "ok": proc.returncode == 0,
            "args": cli_args,
            "returncode": proc.returncode,
            "ms": elapsed_ms,
            "tab_used": tab_used,
            "est_tokens": max(1, len(stdout) // 4) if stdout else 0,
        }
        if parsed_ok:
            out["data"] = parsed_val
        else:
            out["stdout"] = stdout.strip()
        if stderr:
            out["stderr"] = stderr
        if proc.returncode != 0:
            err_msg = stderr or stdout.strip() or f"opencli exited with code {proc.returncode}"
            out["error"] = err_msg[:1000]
        return out
    except subprocess.TimeoutExpired as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "args": cli_args,
            "returncode": -1,
            "ms": elapsed_ms,
            "tab_used": bool(relay and (relay.tab_created or tab_id is not None)),
            "error": f"opencli timed out after {timeout}s",
            "stderr": (exc.stderr.decode("utf-8", errors="replace").strip() if isinstance(exc.stderr, bytes) else str(exc.stderr or "")).strip(),
        }
    finally:
        if relay is not None:
            relay.close()
