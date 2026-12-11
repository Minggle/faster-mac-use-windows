# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""On-demand Chrome CDP extension lifecycle (install, in-place reload, triggerAction)."""

from __future__ import annotations

import base64
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import sys
import time
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_TIMEOUT = 15.0


def _ensure_loopback(host: str, context: str) -> str:
    clean = (host or "").strip().lower().strip("[]")
    if clean not in _LOOPBACK_HOSTS:
        raise RuntimeError(f"Refusing non-loopback CDP {context} host {host!r}; loopback only")
    return clean


def default_chrome_user_data_dir(channel: str = "stable") -> Path:
    ch = (channel or "stable").strip().lower()
    home = Path.home()
    if sys.platform == "darwin":
        names = {
            "stable": "Chrome",
            "beta": "Chrome Beta",
            "dev": "Chrome Dev",
            "canary": "Chrome Canary",
        }
        return home / "Library" / "Application Support" / "Google" / names.get(ch, "Chrome")
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        names = {
            "stable": "Chrome",
            "beta": "Chrome Beta",
            "dev": "Chrome Dev",
            "canary": "Chrome SxS",
        }
        return local / "Google" / names.get(ch, "Chrome") / "User Data"
    names = {
        "stable": "google-chrome",
        "beta": "google-chrome-beta",
        "dev": "google-chrome-unstable",
        "canary": "google-chrome-canary",
    }
    return home / ".config" / names.get(ch, "google-chrome")


def resolve_chrome_cdp_ws_url(
    *,
    ws_endpoint: str | None = None,
    browser_url: str | None = None,
    user_data_dir: str | None = None,
    channel: str = "stable",
    timeout: float = 4.0,
) -> str:
    """Resolve Chrome's loopback browser CDP WebSocket URL strictly on demand."""
    explicit_ws = str(ws_endpoint or "").strip()
    explicit_http = str(browser_url or "").strip()
    if not explicit_ws and not explicit_http:
        env_url = os.environ.get("FMU_CHROME_CDP_URL", "").strip()
        if env_url.startswith(("ws://", "wss://")):
            explicit_ws = env_url
        elif env_url:
            explicit_http = env_url

    if explicit_ws:
        parsed = urlparse(explicit_ws)
        if parsed.scheme != "ws":
            raise RuntimeError(f"Unsupported CDP WebSocket scheme in {explicit_ws!r}; expected ws://")
        _ensure_loopback(parsed.hostname or "", "wsEndpoint")
        return explicit_ws

    if explicit_http:
        parsed = urlparse(explicit_http)
        if parsed.scheme != "http":
            raise RuntimeError(f"Unsupported CDP browserUrl scheme in {explicit_http!r}; expected http://")
        _ensure_loopback(parsed.hostname or "", "browserUrl")
        ver_url = explicit_http.rstrip("/") + "/json/version"
        req = Request(ver_url, headers={"Accept": "application/json"})
        with urlopen(req, timeout=timeout) as resp:
            info = json.loads(resp.read().decode("utf-8", errors="replace"))
        ws_url = str(info.get("webSocketDebuggerUrl") or "").strip()
        if not ws_url:
            raise RuntimeError(f"Chrome CDP endpoint {ver_url} did not return webSocketDebuggerUrl")
        ws_parsed = urlparse(ws_url)
        _ensure_loopback(ws_parsed.hostname or "", "webSocketDebuggerUrl")
        return ws_url

    data_dir = Path(user_data_dir).expanduser() if user_data_dir else default_chrome_user_data_dir(channel)
    port_file = data_dir / "DevToolsActivePort"
    if not port_file.is_file():
        raise RuntimeError(
            f"Chrome remote debugging endpoint not found at {port_file}. "
            "Enable remote debugging at chrome://inspect/#remote-debugging (or launch Chrome with "
            "--remote-debugging-port and --enable-unsafe-extension-debugging), or pass browserUrl/wsEndpoint."
        )
    lines = [ln.strip() for ln in port_file.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if len(lines) < 2 or not lines[0].isdigit():
        raise RuntimeError(f"Invalid DevToolsActivePort contents in {port_file}")
    port = int(lines[0])
    ws_path = lines[1] if lines[1].startswith("/") else f"/{lines[1]}"
    return f"ws://127.0.0.1:{port}{ws_path}"


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("CDP WebSocket closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


class _CdpBrowserClient:
    """Minimal loopback-only RFC 6455 JSON-RPC client for Chrome browser CDP."""

    def __init__(self, ws_url: str, *, timeout: float = _DEFAULT_TIMEOUT) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme != "ws":
            raise RuntimeError(f"Expected ws:// URL, got {ws_url!r}")
        self._host = _ensure_loopback(parsed.hostname or "", "WebSocket")
        self._port = int(parsed.port or 80)
        self._path = parsed.path or "/"
        if parsed.query:
            self._path = f"{self._path}?{parsed.query}"
        self._timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._next_id = 1

    def __enter__(self) -> _CdpBrowserClient:
        self.connect()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def connect(self) -> None:
        sock = socket.create_connection((self._host, self._port), timeout=self._timeout)
        sock.settimeout(self._timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        req = (
            f"GET {self._path} HTTP/1.1\r\n"
            f"Host: {self._host}:{self._port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        try:
            sock.sendall(req.encode("ascii"))
            header_buf = bytearray()
            while b"\r\n\r\n" not in header_buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("Chrome closed CDP WebSocket during handshake")
                header_buf.extend(chunk)
                if len(header_buf) > 65536:
                    raise RuntimeError("Oversized CDP WebSocket handshake response")
            head, _rest = bytes(header_buf).split(b"\r\n\r\n", 1)
            status_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            if " 101 " not in status_line:
                raise RuntimeError(f"Chrome CDP handshake rejected ({status_line.strip()})")
            headers: dict[str, str] = {}
            for line in head.split(b"\r\n")[1:]:
                if b":" in line:
                    k, v = line.split(b":", 1)
                    headers[k.decode("latin-1").strip().lower()] = v.decode("latin-1").strip()
            if headers.get("sec-websocket-accept") != expected_accept:
                raise RuntimeError("Invalid Sec-WebSocket-Accept from Chrome CDP")
            self._sock = sock
        except Exception:
            sock.close()
            raise

    def close(self) -> None:
        if self._sock is not None:
            with suppress(OSError):
                self._send_frame(b"", opcode=0x8)
            try:
                self._sock.close()
            finally:
                self._sock = None

    def _send_frame(self, payload: bytes, *, opcode: int = 0x1) -> None:
        if self._sock is None:
            raise RuntimeError("CDP WebSocket is not connected")
        mask_key = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        if self._sock is None:
            raise RuntimeError("CDP WebSocket is not connected")
        chunks: list[bytes] = []
        while True:
            b0, b1 = _recv_exact(self._sock, 2)
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", _recv_exact(self._sock, 2))[0]
            elif length == 127:
                length = struct.unpack("!Q", _recv_exact(self._sock, 8))[0]
            mask_key = _recv_exact(self._sock, 4) if masked else b""
            payload = _recv_exact(self._sock, length) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise ConnectionError("Chrome CDP WebSocket closed by browser")
            if opcode == 0x9:
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode == 0xA:
                continue
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8", errors="replace")

    def send(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg = {"id": req_id, "method": method, "params": params or {}}
        deadline = time.monotonic() + float(timeout if timeout is not None else self._timeout)
        self._send_frame(json.dumps(msg, separators=(",", ":")).encode("utf-8"), opcode=0x1)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"CDP {method} timed out after {timeout or self._timeout:.1f}s")
            if self._sock is not None:
                self._sock.settimeout(remaining)
            raw = self._recv_message()
            data = json.loads(raw)
            if data.get("id") != req_id:
                continue
            if "error" in data and data["error"]:
                err = data["error"]
                err_msg = err.get("message") if isinstance(err, dict) else str(err)
                if method.startswith("Extensions.") and "not found" in str(err_msg).lower():
                    raise RuntimeError(
                        f"Chrome rejected {method} ({err_msg}). Enable remote debugging at "
                        "chrome://inspect/#remote-debugging or launch Chrome with --enable-unsafe-extension-debugging."
                    )
                raise RuntimeError(f"CDP {method} failed: {err_msg}")
            res = data.get("result")
            return res if isinstance(res, dict) else {}


def _match_cdp_extension(items: list[dict[str, Any]], id_or_name: str) -> dict[str, Any]:
    needle = str(id_or_name or "").strip()
    if not needle:
        raise ValueError("Extension id or name is required")
    low = needle.lower()
    for pred in (
        lambda e: str(e.get("id") or "") == needle,
        lambda e: str(e.get("id") or "").lower() == low,
        lambda e: str(e.get("name") or "") == needle,
        lambda e: str(e.get("name") or "").lower() == low,
        lambda e: low in str(e.get("name") or "").lower(),
    ):
        hits = [e for e in items if pred(e)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            choices = ", ".join(f'{json.dumps(e.get("name", ""))} (id={e.get("id", "")})' for e in hits[:8])
            raise RuntimeError(f"Multiple Chrome extensions match {needle!r}: {choices}; pass the exact extension ID")
    raise RuntimeError(f"No Chrome extension found matching {needle!r}")


def _list_cdp_extensions(client: _CdpBrowserClient) -> list[dict[str, Any]]:
    res = client.send("Extensions.getExtensions", {})
    raw = res.get("extensions")
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def install_unpacked_extension(
    path: str,
    *,
    enable_in_incognito: bool = False,
    ws_endpoint: str | None = None,
    browser_url: str | None = None,
    user_data_dir: str | None = None,
    channel: str = "stable",
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Install (or reload in place) an unpacked Chrome extension from an absolute directory path."""
    raw_path = str(path or "").strip()
    if not raw_path:
        raise ValueError("installExtension requires a non-empty unpacked extension directory path")
    ext_dir = Path(raw_path).expanduser().resolve()
    if not ext_dir.is_dir():
        raise ValueError(f"Extension directory does not exist: {ext_dir}")
    if not (ext_dir / "manifest.json").is_file():
        raise ValueError(f"No manifest.json found in extension directory: {ext_dir}")

    ws_url = resolve_chrome_cdp_ws_url(
        ws_endpoint=ws_endpoint,
        browser_url=browser_url,
        user_data_dir=user_data_dir,
        channel=channel,
    )
    params: dict[str, Any] = {"path": str(ext_dir)}
    if enable_in_incognito:
        params["enableInIncognito"] = True

    with _CdpBrowserClient(ws_url, timeout=timeout) as client:
        res = client.send("Extensions.loadUnpacked", params, timeout=timeout)
        ext_id = str(res.get("id") or "").strip()
        if not ext_id:
            raise RuntimeError(f"Chrome Extensions.loadUnpacked returned no extension id: {res!r}")
        info: dict[str, Any] = {"id": ext_id, "path": str(ext_dir), "enabled": True}
        with suppress(RuntimeError):
            for item in _list_cdp_extensions(client):
                if str(item.get("id") or "") == ext_id:
                    info.update(
                        {
                            "name": str(item.get("name") or ""),
                            "version": str(item.get("version") or ""),
                            "enabled": bool(item.get("enabled", True)),
                            "path": str(item.get("path") or ext_dir),
                        }
                    )
                    break
        return info


def reload_unpacked_extension(
    id_or_name: str = "",
    *,
    path: str | None = None,
    enable_in_incognito: bool = False,
    ws_endpoint: str | None = None,
    browser_url: str | None = None,
    user_data_dir: str | None = None,
    channel: str = "stable",
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Reload an unpacked Chrome extension in place (preserving extension ID and storage)."""
    if path and str(path).strip():
        out = install_unpacked_extension(
            str(path),
            enable_in_incognito=enable_in_incognito,
            ws_endpoint=ws_endpoint,
            browser_url=browser_url,
            user_data_dir=user_data_dir,
            channel=channel,
            timeout=timeout,
        )
        out["reloaded"] = True
        return out

    needle = str(id_or_name or "").strip()
    if not needle:
        raise ValueError("reloadExtension requires an extension id/name or unpacked path")
    ws_url = resolve_chrome_cdp_ws_url(
        ws_endpoint=ws_endpoint,
        browser_url=browser_url,
        user_data_dir=user_data_dir,
        channel=channel,
    )
    with _CdpBrowserClient(ws_url, timeout=timeout) as client:
        items = _list_cdp_extensions(client)
        target = _match_cdp_extension(items, needle)
        ext_path = str(target.get("path") or "").strip()
        if not ext_path:
            raise RuntimeError(
                f"Extension {target.get('name') or target.get('id')} has no unpacked path; "
                "pass path='<unpacked-dir>' to reload in place"
            )
        params: dict[str, Any] = {"path": ext_path}
        if enable_in_incognito:
            params["enableInIncognito"] = True
        res = client.send("Extensions.loadUnpacked", params, timeout=timeout)
        ext_id = str(res.get("id") or target.get("id") or "").strip()
        return {
            "id": ext_id,
            "name": str(target.get("name") or ""),
            "version": str(target.get("version") or ""),
            "path": ext_path,
            "enabled": bool(target.get("enabled", True)),
            "reloaded": True,
        }


def trigger_extension_action(
    id_or_name: str,
    *,
    target_id: str | None = None,
    url: str | None = None,
    ws_endpoint: str | None = None,
    browser_url: str | None = None,
    user_data_dir: str | None = None,
    channel: str = "stable",
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Trigger the toolbar action of an installed Chrome extension on a target page."""
    needle = str(id_or_name or "").strip()
    if not needle:
        raise ValueError("triggerExtensionAction requires a non-empty extension id or name")
    ws_url = resolve_chrome_cdp_ws_url(
        ws_endpoint=ws_endpoint,
        browser_url=browser_url,
        user_data_dir=user_data_dir,
        channel=channel,
    )
    with _CdpBrowserClient(ws_url, timeout=timeout) as client:
        items = _list_cdp_extensions(client)
        target_ext = _match_cdp_extension(items, needle)
        ext_id = str(target_ext.get("id") or "").strip()
        resolved_target = str(target_id or "").strip()
        resolved_url = str(url or "").strip()

        if not resolved_target:
            t_res = client.send("Target.getTargets", {}, timeout=timeout)
            targets = [t for t in (t_res.get("targetInfos") or []) if isinstance(t, dict) and t.get("type") == "page"]
            if resolved_url:
                exact = [t for t in targets if str(t.get("url") or "") == resolved_url]
                partial = [t for t in targets if resolved_url in str(t.get("url") or "")]
                chosen = (exact or partial or [None])[0]
                if chosen is None:
                    raise RuntimeError(f"No Chrome page target found matching url {resolved_url!r}")
            else:
                non_internal = [
                    t
                    for t in targets
                    if not str(t.get("url") or "").startswith(("chrome://", "devtools://", "chrome-extension://"))
                ]
                chosen = (non_internal or targets or [None])[0]
                if chosen is None:
                    raise RuntimeError("No open Chrome page target available for triggerExtensionAction")
            resolved_target = str(chosen.get("targetId") or "").strip()
            resolved_url = str(chosen.get("url") or resolved_url)

        client.send("Extensions.triggerAction", {"id": ext_id, "targetId": resolved_target}, timeout=timeout)
        return {
            "id": ext_id,
            "name": str(target_ext.get("name") or ""),
            "targetId": resolved_target,
            "url": resolved_url,
            "triggered": True,
        }
