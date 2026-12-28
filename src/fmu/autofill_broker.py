# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Same-user Agent Autofill delivery. Only the browser engine sees a redeemed value."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys

HANDLE = re.compile(r"afh_v1_[A-Za-z0-9_-]+")
STANDIN_RE = re.compile(r"hidden_[a-z0-9_]+_[0-9a-f]{10}")


class LocalSecretVault:
    """In-memory / env-backed local resolver for zero-plaintext `hidden_*` credential stand-ins."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._by_standin: dict[str, str] = dict(initial or {})

    def register(self, standin: str, secret_value: str) -> None:
        if not STANDIN_RE.fullmatch(standin):
            raise ValueError(f"Invalid credential stand-in format: {standin!r}")
        self._by_standin[standin] = secret_value

    def resolve(self, standin: str) -> str:
        if standin in self._by_standin:
            return self._by_standin[standin]
        env_key = f"FMU_SECRET_{standin.upper()}"
        if env_key in os.environ:
            return os.environ[env_key]
        raise KeyError(f"Unresolved credential stand-in: {standin}")

    def resolve_tree(self, data):
        if isinstance(data, str):
            if STANDIN_RE.fullmatch(data):
                return self.resolve(data)
            if "hidden_" in data:
                return STANDIN_RE.sub(lambda m: self.resolve(m.group(0)), data)
            return data
        if isinstance(data, list):
            return [self.resolve_tree(v) for v in data]
        if isinstance(data, dict):
            return {k: self.resolve_tree(v) for k, v in data.items()}
        return data


def _peer_uid(peer: socket.socket) -> int:
    if sys.platform == "darwin":
        # LOCAL_PEERCRED returns xucred (version, effective UID, ...).
        return struct.unpack_from("=II", peer.getsockopt(0, 1, 80))[1]
    if sys.platform.startswith("linux"):
        return struct.unpack("=iII", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
    raise OSError("Unsupported local peer credentials")


def redeem(handle: str, target: str, document: str) -> dict[str, str]:
    import http.client

    if not HANDLE.fullmatch(handle) or document != target:
        raise ValueError("Invalid autofill handle or origin")
    path = Path(os.environ.get("FMU_AUTOFILL_SOCKET") or Path.home() / ".local/state/agent-autofill/broker.sock")
    try:
        meta = path.lstat()
        if not stat.S_ISSOCK(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o600 or meta.st_uid != os.geteuid():
            raise OSError
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(3)
            peer.connect(str(path))
            if _peer_uid(peer) != os.geteuid():
                raise OSError
            body = json.dumps(dict(handle=handle, target_origin=target, document_origin=document)).encode()
            peer.sendall(f"POST /v1/redeem-local HTTP/1.1\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
            with http.client.HTTPResponse(peer) as response:
                response.begin()
                if response.status == 403:
                    raise RuntimeError("Autofill handle expired, already used or for another origin")
                if response.status != 200:
                    raise OSError
                fields = json.loads(response.read())
                if isinstance(fields, dict) and fields and all(isinstance(v, str) for v in fields.values()):
                    return fields
    except (OSError, ValueError, http.client.HTTPException, struct.error):
        pass
    raise RuntimeError("Agent Autofill broker unavailable or invalid response")


class Reflections:
    """Mask page echoes (including eval results and diagnostics) without retaining plaintext."""

    def __init__(self) -> None:
        self._lengths: dict[int, set[int]] = {}

    def add(self, values: list[str]) -> None:
        # Python strings use a per-process keyed hash. Only equality matters here.
        for value in values:
            if value:
                self._lengths.setdefault(len(value), set()).add(hash(value))

    def mask(self, data):
        if isinstance(data, list):
            return [self.mask(v) for v in data]
        if isinstance(data, dict):
            return {k: self.mask(v) for k, v in data.items()}
        if not isinstance(data, str):
            return data
        for size in sorted(self._lengths, reverse=True):
            matches = self._lengths[size]
            if len(data) == size and hash(data) in matches:
                return "[redacted]"
            if size < 3:
                continue
            start = 0
            parts = []
            for i in range(len(data) - size + 1):
                if i >= start and hash(data[i:i + size]) in matches:
                    parts.extend((data[start:i], "[redacted]"))
                    start = i + size
            if parts:
                data = "".join([*parts, data[start:]])
        return data
