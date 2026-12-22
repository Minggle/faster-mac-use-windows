# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Shared Node ESM harness for running extension/background.js and extension/lib/*.js in tests."""

from __future__ import annotations

import atexit
import json
import os
from pathlib import Path
import subprocess
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = ROOT / "extension"
EXT_LIB_DIR = EXT_DIR / "lib"
BG_JS_PATH = EXT_DIR / "background.js"


def extension_js_files() -> list[Path]:
    return [BG_JS_PATH, *sorted(EXT_LIB_DIR.glob("*.js"))]


def _relay_setup_js(relay_port: int | None) -> str:
    if relay_port is not None:
        target_url = json.dumps(f"ws://127.0.0.1:{relay_port}/ext")
        return (
            "const __FmuOrigWebSocket = globalThis.WebSocket;\n"
            "globalThis.WebSocket = class extends __FmuOrigWebSocket {\n"
            "  constructor(url, protocols) {\n"
            f'    const rewritten = url === "ws://127.0.0.1:19222/ext" ? {target_url} : url;\n'
            "    if (protocols !== undefined) super(rewritten, protocols);\n"
            "    else super(rewritten);\n"
            "  }\n"
            "};\n"
        )
    return (
        "globalThis.WebSocket = class {\n"
        "  static CONNECTING = 0;\n"
        "  static OPEN = 1;\n"
        "  static CLOSING = 2;\n"
        "  static CLOSED = 3;\n"
        "  constructor() { this.readyState = 3; }\n"
        "  send() {}\n"
        "  close() {}\n"
        "};\n"
    )


def build_bg_esm_script(
    preamble: str,
    body: str = "",
    *,
    relay_port: int | None = None,
    keepalive: bool = False,
    json_result: bool = False,
) -> str:
    bg_uri = json.dumps(BG_JS_PATH.as_uri())
    parts = [
        _relay_setup_js(relay_port),
        preamble,
        f"const __fmuBg = await import({bg_uri});",
        "Object.assign(globalThis, __fmuBg);",
    ]
    if relay_port is None:
        parts.append(
            "if (__fmuBg.extState && __fmuBg.extState.reconnectTimer) {\n"
            "  clearTimeout(__fmuBg.extState.reconnectTimer);\n"
            "  __fmuBg.extState.reconnectTimer = null;\n"
            "}"
        )
    if json_result:
        parts.append(
            "(async () => {\n"
            f"{body}\n"
            "})().then((res) => {\n"
            "  process.stdout.write(JSON.stringify(res));\n"
            "  process.exit(0);\n"
            "}).catch((err) => {\n"
            "  process.stderr.write(String((err && err.stack) || err));\n"
            "  process.exit(1);\n"
            "});"
        )
    elif body:
        parts.append(body)
    if keepalive:
        parts.insert(0, "process.stdin.resume(); process.stdin.on('end', () => process.exit(0));")
    return "\n".join(parts) + "\n"


def run_bg_node(
    preamble: str,
    body: str = "",
    *,
    relay_port: int | None = None,
    timeout: float = 15.0,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    script = build_bg_esm_script(preamble, body, relay_port=relay_port)
    return subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )


def run_bg_json(
    preamble: str,
    body: str,
    *,
    relay_port: int | None = None,
    timeout: float = 15.0,
) -> Any:
    script = build_bg_esm_script(preamble, body, relay_port=relay_port, json_result=True)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"MV3 node script failed (rc={proc.returncode}):\nSTDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}"
        )
    return json.loads(proc.stdout)


def spawn_bg_node(
    preamble: str,
    *,
    relay_port: int,
    body: str = "",
    keepalive: bool = True,
) -> subprocess.Popen[str]:
    script = build_bg_esm_script(preamble, body, relay_port=relay_port, keepalive=keepalive)
    proc = subprocess.Popen(
        ["node", "--input-type=module", "-e", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    atexit.register(stop_bg_node, proc)
    return proc


def stop_bg_node(proc: subprocess.Popen[str] | None, *, timeout: float = 2.0) -> None:
    if proc is None:
        return
    if proc.stdin:
        proc.stdin.close()
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()
