#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Cross-platform 4-Tier opaque-box E2E test suite for Faster Mac Use (E1, E2, E3, E4, E6-web, E7-web/guard, E8, Tier 3, Tier 4).

Runs cleanly on win32 and darwin with zero skips and zero mocks for browser/MV3/CLI/daemon flows.
Supports both `pytest tests/test_e2e_cross_platform.py` and `python3 tests/test_e2e_cross_platform.py`.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Iterator
import unittest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
SRC_DIR = ROOT / "src"
BENCHMARKS_DIR = ROOT / "benchmarks"

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARKS_DIR))

from e2e_harness import (  # noqa: E402
    BIN_FMU,
    E2EEnv,
    E2EFixtureServer,
    McpStdioClient,
    RealExtensionBrowser,
    allocate_free_port,
    browser_fixture_headless,
    find_playwright_chromium_executable,
    run_cli,
    runtime_session,
    tier_marker,
)

ATTRIBUTION_LINE = "Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)"
from fmu import __version__ as EXPECTED_VERSION
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _png_dimensions(path: Path) -> tuple[int, int]:
    raw = path.read_bytes()
    if len(raw) < 24 or raw[:8] != PNG_MAGIC:
        raise AssertionError(f"Expected valid PNG header at {path}, got {raw[:16]!r}")
    w, h = struct.unpack(">II", raw[16:24])
    return int(w), int(h)


def _ws_connect_localhost(port: int, path: str = "/ext") -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(5.0)
    sock.connect(("127.0.0.1", port))
    ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
    handshake = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {ws_key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(handshake.encode("ascii"))
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("WebSocket handshake closed prematurely")
        buf += chunk
    if b"101 Switching Protocols" not in buf:
        raise AssertionError(f"Unexpected WebSocket handshake response: {buf!r}")
    return sock


def _ws_send_masked_text(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    mask_key = os.urandom(4)
    hdr = bytearray([0x81])
    n = len(payload)
    if n < 126:
        hdr.append(0x80 | n)
    elif n <= 65535:
        hdr.append(0x80 | 126)
        hdr.extend(struct.pack("!H", n))
    else:
        hdr.append(0x80 | 127)
        hdr.extend(struct.pack("!Q", n))
    hdr.extend(mask_key)
    mask_rep = (mask_key * ((n + 3) // 4))[:n]
    masked = (int.from_bytes(payload, "big") ^ int.from_bytes(mask_rep, "big")).to_bytes(n, "big") if n else b""
    sock.sendall(bytes(hdr) + masked)


def _ws_recv_text(sock: socket.socket) -> str:
    def _exact(count: int) -> bytes:
        out = bytearray()
        while len(out) < count:
            chunk = sock.recv(count - len(out))
            if not chunk:
                raise ConnectionError("EOF reading WebSocket frame")
            out.extend(chunk)
        return bytes(out)

    while True:
        hdr = _exact(2)
        opcode = hdr[0] & 0x0F
        masked = (hdr[1] & 0x80) != 0
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", _exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _exact(8))[0]
        mask_key = _exact(4) if masked else b""
        payload = _exact(length) if length else b""
        if masked and payload:
            mask_rep = (mask_key * ((length + 3) // 4))[:length]
            payload = (int.from_bytes(payload, "big") ^ int.from_bytes(mask_rep, "big")).to_bytes(length, "big")
        if opcode == 0x9:
            # Reply to ping with pong
            pong_hdr = bytearray([0x8A, 0x80 | len(payload)]) + b"\x00\x00\x00\x00"
            sock.sendall(bytes(pong_hdr) + payload)
            continue
        if opcode == 0x8:
            raise ConnectionError("WebSocket closed by peer")
        return payload.decode("utf-8", errors="replace")


@contextmanager
def _chromium_with_extra_extensions(
    bridge_port: int,
    runtime: Any,
    extra_ext_names: list[str],
) -> Iterator[tuple[Any, Any]]:
    """Launch real Playwright full Chromium with the patched bridge extension plus real dummy MV3 extensions."""
    from playwright.sync_api import sync_playwright

    src_ext = ROOT / "extension"
    tmpdir = tempfile.TemporaryDirectory(prefix="fmu-e2e-multiext-")
    pw = None
    ctx = None
    try:
        tmp_root = Path(tmpdir.name)
        bridge_ext_dir = tmp_root / "bridge_ext"
        profile_dir = tmp_root / "profile"
        shutil.copytree(src_ext, bridge_ext_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)
        target_ws = f"ws://127.0.0.1:{bridge_port}/ext"
        for candidate in [bridge_ext_dir / "background.js", *sorted((bridge_ext_dir / "lib").glob("*.js"))]:
            if not candidate.is_file():
                continue
            src_text = candidate.read_text(encoding="utf-8")
            if "ws://127.0.0.1:19222/ext" in src_text:
                candidate.write_text(src_text.replace("ws://127.0.0.1:19222/ext", target_ws), encoding="utf-8")

        ext_dirs = [str(bridge_ext_dir)]
        for idx, ext_name in enumerate(extra_ext_names):
            d = tmp_root / f"dummy_ext_{idx}"
            d.mkdir(parents=True, exist_ok=True)
            manifest = {
                "manifest_version": 3,
                "name": ext_name,
                "version": "1.0.0",
                "description": f"Real test extension {ext_name}",
            }
            (d / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            ext_dirs.append(str(d))

        joined_dirs = ",".join(ext_dirs)
        args = [
            f"--disable-extensions-except={joined_dirs}",
            f"--load-extension={joined_dirs}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--window-size=640,480",
            "--window-position=60,60",
        ]
        if browser_fixture_headless():
            args.append("--headless=new")

        bridge = runtime.browser.ensure_bridge()
        pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {"headless": False, "args": args}
        fallback_exe = find_playwright_chromium_executable(pw)
        if fallback_exe:
            launch_kwargs["executable_path"] = fallback_exe
        else:
            launch_kwargs["channel"] = "chromium"
        ctx = pw.chromium.launch_persistent_context(
            str(profile_dir),
            **launch_kwargs,
        )
        if not ctx.service_workers:
            ctx.wait_for_event("serviceworker", timeout=15000)
        if not bridge.wait_connected(timeout=15.0):
            raise TimeoutError(f"MV3 extension failed to connect to port {bridge_port}")
        yield ctx, bridge
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass
        tmpdir.cleanup()


def _trigger_extension_download(rt: Any, tab: Any, download_url: str, filename: str | None = None) -> None:
    """Trigger a real browser download inside an already-open extension tab."""
    dl_attr = f"a.download = {json.dumps(filename)};" if filename else ""
    rt.execute(
        {
            "code": (
                f'await cua.getTab({json.dumps(tab.tab_id)}).eval('
                f'"(() => {{ const a = document.createElement(\'a\'); a.href = {json.dumps(download_url)}; '
                f'{dl_attr} document.body.appendChild(a); a.click(); a.remove(); return true; }})()"'
                ");"
            )
        }
    )


def _wait_for_downloads(bridge: Any, min_count: int = 1, timeout: float = 8.0) -> list[dict[str, Any]]:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        with bridge._downloads_lock:
            items = list(bridge.recent_downloads)
        if len(items) >= min_count:
            return items
        time.sleep(0.05)
    with bridge._downloads_lock:
        return list(bridge.recent_downloads)


# ============================================================================
# E1: CLI & Attribution
# ============================================================================


@tier_marker("tier1", "cross_platform")
class TestE1CliAttributionTier1(unittest.TestCase):
    def test_e1_t1_01_version_and_attribution(self) -> None:
        with E2EEnv() as env:
            for flag in ("--version", "-v", "version"):
                res = run_cli(flag, env=env)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(f"faster-mac-use {EXPECTED_VERSION}", res.stdout)
                self.assertIn(ATTRIBUTION_LINE, res.stdout)
                self.assertIn("AGPL-3.0-only", res.stdout)

    def test_e1_t1_02_help_text(self) -> None:
        with E2EEnv() as env:
            for flag in ("--help", "-h", "help"):
                res = run_cli(flag, env=env)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn("Usage:", res.stdout)
                for token in (
                    "mcp",
                    "setup",
                    "--status",
                    "--highlight",
                    "--stop",
                    "--resume",
                    "--live-view",
                    "--perf",
                    "replay",
                    "--reset",
                    "--shutdown",
                    "--daemon",
                ):
                    self.assertIn(token, res.stdout)

    def test_e1_t1_03_json_arg_and_stdin_execution(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            arg_res = run_cli(
                json.dumps({"surface": "web", "mode": "headless", "url": srv.url("/pricing")}),
                env=env,
            )
            self.assertEqual(arg_res.returncode, 0, arg_res.stderr)
            self.assertIn("# web tab=", arg_res.stdout)
            self.assertIn("Generate Quote Token", arg_res.stdout)

            stdin_res = run_cli(input_text='{"reset": true}\n', env=env)
            self.assertEqual(stdin_res.returncode, 0, stdin_res.stderr)
            self.assertIn("# fmu runtime reset", stdin_res.stdout)

    def test_e1_t1_04_mcp_stdio_handshake_and_tools(self) -> None:
        with E2EEnv() as env:
            with McpStdioClient(env=env) as mcp:
                init_resp = mcp.initialize()
                result = init_resp["result"]
                self.assertEqual(result["protocolVersion"], "2025-03-26")
                self.assertEqual(result["serverInfo"]["name"], "faster-mac-use")
                self.assertEqual(result["serverInfo"]["title"], ATTRIBUTION_LINE)
                self.assertEqual(result["serverInfo"]["version"], EXPECTED_VERSION)

                ping_resp = mcp.request("ping")
                self.assertEqual(ping_resp["result"], {})

                list_resp = mcp.request("tools/list")
                tools = list_resp["result"]["tools"]
                self.assertTrue(any(t["name"] == "cua" for t in tools))
                cua_schema = next(t for t in tools if t["name"] == "cua")
                self.assertIn("code", cua_schema["inputSchema"]["properties"])

                call_resp = mcp.call_tool({"bridgeStatus": True})
                self.assertFalse(call_resp["result"]["isError"])
                text = call_resp["result"]["content"][0]["text"]
                self.assertIn("# fmu-web bridge", text)

    def test_e1_t1_05_setup_skill_and_antigravity(self) -> None:
        with E2EEnv() as env:
            home_skill = env.root / "home_skill"
            res_skill = run_cli("setup", "--skill-only", "--home", str(home_skill), env=env)
            self.assertEqual(res_skill.returncode, 0, res_skill.stderr)
            self.assertIn("# fmu-setup mode=applied", res_skill.stdout)
            self.assertTrue((home_skill / ".agents" / "skills" / "browser-routing" / "SKILL.md").is_file())

            home_agy = env.root / "home_agy"
            res_agy = run_cli(
                "setup", "--antigravity", "--use-installed-bin", "--home", str(home_agy), env=env
            )
            self.assertEqual(res_agy.returncode, 0, res_agy.stderr)
            self.assertIn("# fmu-setup mode=applied", res_agy.stdout)
            plugin_dir = home_agy / ".gemini" / "config" / "plugins" / "faster-mac-use"
            for rel in (
                "plugin.json",
                "mcp_config.json",
                "skills/browser-routing/SKILL.md",
                "rules/AGENTS.md",
                "assets/logo.svg",
            ):
                self.assertTrue((plugin_dir / rel).is_file(), f"Missing plugin artifact: {rel}")
            mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
            server = mcp_cfg["mcpServers"]["faster-mac-use"]
            self.assertTrue(Path(server["command"]).is_absolute())
            # Exercise the generated command as a desktop host would: no venv
            # activation and a working directory unrelated to the checkout.
            detached_env = dict(env.env)
            detached_env.pop("VIRTUAL_ENV", None)
            detached_env["PATH"] = os.path.dirname(os.__file__)
            result = subprocess.run(
                [server["command"], *server["args"]],
                input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n",
                capture_output=True, text=True, encoding="utf-8", timeout=20,
                cwd=home_agy, env=detached_env,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["result"]["serverInfo"]["name"], "faster-mac-use")

    def test_e1_t1_06_setup_dry_run(self) -> None:
        with E2EEnv() as env:
            dry_home = env.root / "home_dry"
            dry_home.mkdir(parents=True, exist_ok=True)
            res = run_cli("setup", "--dry-run", "--antigravity", "--all", "--home", str(dry_home), env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("# fmu-setup mode=dry-run", res.stdout)
            self.assertIn("- Would write:", res.stdout)
            self.assertEqual(list(dry_home.iterdir()), [])


@tier_marker("tier2", "cross_platform")
class TestE1CliAttributionTier2(unittest.TestCase):
    def test_e1_t2_01_invalid_json_arg_and_stdin(self) -> None:
        with E2EEnv() as env:
            arg_res = run_cli("{not-valid-json", env=env)
            self.assertEqual(arg_res.returncode, 2)
            self.assertIn("Error: Invalid JSON argument", arg_res.stderr)
            self.assertNotIn("Traceback", arg_res.stderr)

            stdin_res = run_cli(input_text="not-json-stdin\n", env=env)
            self.assertEqual(stdin_res.returncode, 2)
            self.assertIn("Error: Invalid JSON on stdin", stdin_res.stderr)
            self.assertNotIn("Traceback", stdin_res.stderr)

    def test_e1_t2_02_non_object_json_payload(self) -> None:
        with E2EEnv() as env:
            for payload in ("[1, 2, 3]", '"just-a-string"'):
                res = run_cli(payload, env=env)
                self.assertEqual(res.returncode, 2)
                self.assertIn("Error: Request payload must be a JSON object.", res.stderr)
                self.assertNotIn("Traceback", res.stderr)

    def test_e1_t2_03_empty_stdin_usage(self) -> None:
        with E2EEnv() as env:
            res = run_cli(input_text="", env=env)
            self.assertEqual(res.returncode, 2)
            self.assertIn("Usage:", res.stderr)

    def test_e1_t2_04_invalid_and_missing_live_view(self) -> None:
        with E2EEnv() as env:
            miss = run_cli("--live-view", env=env)
            self.assertEqual(miss.returncode, 2)
            self.assertIn("expected 'on' or 'off'", miss.stderr)

            bad = run_cli("--live-view", "maybe", env=env)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("Invalid --live-view value", bad.stderr)
            self.assertIn("expected 'on' or 'off'", bad.stderr)

    def test_e1_t2_05_conflicting_setup_flags(self) -> None:
        with E2EEnv() as env:
            res = run_cli("setup", "--skill-only", "--all", "--home", str(env.root / "h"), env=env)
            self.assertEqual(res.returncode, 2)
            self.assertIn("--skill-only cannot be combined", res.stderr)

    def test_e1_t2_06_mcp_unknown_method_notification_and_malformed_line(self) -> None:
        with E2EEnv() as env:
            with McpStdioClient(env=env) as mcp:
                mcp.initialize()
                mcp.send_raw("{this is malformed json")
                mcp.notify("notifications/some_event", {"ok": True})
                unk = mcp.request("nonexistent/method")
                self.assertEqual(unk["error"]["code"], -32601)
                self.assertIn("Method not found: nonexistent/method", unk["error"]["message"])
                pong = mcp.request("ping")
                self.assertEqual(pong["result"], {})


# ============================================================================
# E2: Python Public API & REPL
# ============================================================================


@tier_marker("tier1", "cross_platform")
class TestE2PublicApiReplTier1(unittest.TestCase):
    def test_e2_t1_01_repl_multi_turn_persistence_and_get_state(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            t1_out = rt.execute(
                {
                    "code": (
                        f'let tab = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");\n'
                        'let shared = { count: 1, tag: "alpha" };'
                    )
                }
            )
            self.assertIn("Generate Quote Token", t1_out)

            t2_out = rt.execute(
                {
                    "code": (
                        'shared["count"] = shared["count"] + 41;\n'
                        'await tab.click("Generate Quote Token");\n'
                        'let stateStr = await cua.getState();\n'
                        'return { count: shared["count"], tag: shared["tag"], stateStr: stateStr };'
                    )
                }
            )
            self.assertIn("ENT-1000-OK", t2_out)
            self.assertIn("'count': 42", t2_out)
            self.assertIn("TabHandle", t2_out)

    def test_e2_t1_02_fluent_chaining_and_auto_flush(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            chained = rt.execute(
                {
                    "code": (
                        f'let tab = await cua.createBrowserTab("headless", "{srv.url("/orders")}");\n'
                        'await tab.fill("Search orders", "Enterprise")'
                        '.select("Order status", "pending")'
                        '.click("Priority Only")'
                        '.click("Apply Filters")'
                        '.diff();'
                    )
                }
            )
            self.assertNotIn("! errors:", chained)
            self.assertIn('Filtered: query="Enterprise" status=pending priority=true', chained)

            # Un-flushed handle at end of block must auto-flush
            auto_flushed = rt.execute(
                {
                    "code": (
                        'tab.click("Inspect #ORD-409").fill("Approval note", "AutoFlush OK").click("Confirm Approval")'
                    )
                }
            )
            self.assertIn("APPROVED #ORD-409", auto_flushed)
            self.assertIn("AutoFlush OK", auto_flushed)

    def test_e2_t1_03_js_python_polyglot_transpilation(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            code = f"""
            let a = 2;
            const b = 3;
            let obj = {{a, b}};
            let merged = {{...obj, label: "ok", flag: true && !false, nilVal: null}};
            let msg = `sum=${{merged["a"] + merged["b"]}}`;
            console.log(msg);
            let caught = "none";
            let fin = false;
            try {{
                await cua.getTab("nonexistent_tab_999");
            }} catch (e) {{
                caught = "caught_err";
            }} finally {{
                fin = true;
            }}
            let tab = await cua.createBrowserTab("headless", "{srv.url('/pricing')}");
            let titleFromArrow = await tab.eval(() => document.title);
            return JSON.stringify({{
                eq: (a === 2 && b !== 9),
                msg: msg,
                caught: caught,
                fin: fin,
                titleFromArrow: titleFromArrow
            }});
            """
            out = rt.execute({"code": code})
            self.assertIn("sum=5", out)
            json_lines = [ln for ln in out.splitlines() if ln.strip().startswith("{")]
            self.assertTrue(json_lines, out)
            parsed = json.loads(json_lines[-1])
            self.assertTrue(parsed["eq"])
            self.assertEqual(parsed["msg"], "sum=5")
            self.assertEqual(parsed["caught"], "caught_err")
            self.assertTrue(parsed["fin"])
            self.assertIn("Acme Pricing", parsed["titleFromArrow"])

    def test_e2_t1_04_callable_url_title_and_value_reads(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            shot_file = env.root / "value_read.png"
            out = rt.execute(
                {
                    "code": (
                        f'let tab = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");\n'
                        'tab.click("Generate Quote Token");\n'
                        'let ev = await tab.evalValue("document.getElementById(\'promo-code\').textContent");\n'
                        'let txt = await tab.textValue("#promo-code");\n'
                        f'let sp = await tab.screenshotValue("{shot_file.as_posix()}");\n'
                        'return { u1: tab.url, u2: tab.url(), t1: tab.title, t2: tab.title(), ev, txt, sp };'
                    )
                }
            )
            self.assertIn("ENT-1000-OK", out)
            self.assertIn(srv.url("/pricing"), out)
            self.assertIn("Acme Pricing", out)
            self.assertTrue(shot_file.is_file())
            w, h = _png_dimensions(shot_file)
            self.assertGreater(w, 0)
            self.assertGreater(h, 0)

    def test_e2_t1_05_method_alias_parity(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
            tab.navigate(srv.url("/orders")).flush()
            self.assertIn("/orders", tab.url())

            out = (
                tab.set("Search orders", "Linear")
                .hover("Apply Filters")
                .click("Apply Filters")
                .sleep(10)
                .wait_for("Filtered:", timeout_ms=2000)
                .readMain("#filter-summary")
                .evaluate("document.getElementById('filter-summary').textContent")
                .viewport(640, 480)
                .diff()
            )
            self.assertNotIn("! errors:", out)
            self.assertIn('query="Linear"', out)
            val = tab.evaluate_value("document.getElementById('filter-summary').textContent")
            self.assertIn('query="Linear"', str(val))
            close_out = rt.cua.closeAgentTabs()
            self.assertIn("playwright=1", close_out)

    def test_e2_t1_06_context_window_tracker_stale_masking(self) -> None:
        from fmu.cua_runtime import ContextWindowTracker

        tracker = ContextWindowTracker()
        snap1 = "# web tab=t1 els=50 crc=1111\n" + "\n".join(
            f'@u{i} button "Row Action {i}"' for i in range(1, 35)
        )
        snap2 = "# web tab=t1 els=50 crc=2222\n" + "\n".join(
            f'@u{i} button "Row Action V2 {i}"' for i in range(1, 35)
        )
        snap3 = "# web tab=t1 els=50 crc=3333\n~ @u1 status \"Updated\""
        tracker.record_turn("web:t1", snap1)
        tracker.record_turn("web:t1", snap2)
        tracker.record_turn("web:t1", snap3)
        m = tracker.metrics()
        self.assertEqual(m["turns"], 3)
        self.assertLess(m["cumulative_input_tokens_masked"], m["cumulative_input_tokens_unmasked"])
        self.assertLess(m["peak_context_masked"], m["peak_context_unmasked"])
        self.assertIn("[stale snapshot masked]", tracker.turns[0].masked_output or "")


@tier_marker("tier2", "cross_platform")
class TestE2PublicApiReplTier2(unittest.TestCase):
    def test_e2_t2_01_repl_sandbox_blocked_vs_safe_imports(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            for mod in ("os", "subprocess", "sys", "urllib.request"):
                with self.assertRaises(ImportError):
                    rt.execute({"code": f"import {mod}"})
            with self.assertRaises((NameError, ImportError)):
                rt.execute({"code": 'open("some_file.txt", "r")'})

            safe_out = rt.execute(
                {
                    "code": (
                        "import json, math, re\n"
                        "from urllib.parse import urlparse\n"
                        'u = urlparse("https://example.org/a/b?x=1")\n'
                        "return json.dumps({'sq': int(math.sqrt(81)), 'host': u.hostname, 'm': bool(re.match(r'^/a', u.path))})"
                    )
                }
            )
            data = json.loads(safe_out)
            self.assertEqual(data, {"sq": 9, "host": "example.org", "m": True})

    def test_e2_t2_02_get_tab_missing_raises_without_blank_spawn(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            for criteria in ("t99", 999999, "nonexistent.example", None):
                with self.assertRaises(RuntimeError):
                    rt.cua.getTab(criteria)
            self.assertEqual(len(rt.browser._tabs), 0)

    def test_e2_t2_03_malformed_steps_errors(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            rt.execute({"surface": "web", "mode": "headless", "url": srv.url("/pricing"), "session": "t1"})
            bad_str = rt.execute({"surface": "web", "session": "t1", "steps": "bad-steps"})
            self.assertIn("Error:", bad_str)
            self.assertIn("'steps' must be a JSON array", bad_str)

            bad_elem = rt.execute({"surface": "web", "session": "t1", "steps": [123]})
            self.assertIn("Error:", bad_elem)
            self.assertIn("step 1 must be a JSON object", bad_elem)

    def test_e2_t2_04_max_eval_chars_truncation(self) -> None:
        from fmu.telemetry import flush_telemetry, load_perf_events

        with E2EEnv(env_overrides={"FMU_MAX_EVAL_CHARS": "120"}) as env, E2EFixtureServer() as srv, runtime_session() as rt:
            out = rt.execute(
                {
                    "surface": "web",
                    "mode": "headless",
                    "url": srv.url("/pricing"),
                    "session": "t1",
                    "steps": [{"op": "eval", "code": "'Z'.repeat(500)"}],
                }
            )
            self.assertIn("... [truncated: showing 120 of 500 chars; set FMU_MAX_EVAL_CHARS to increase]", out)
            flush_telemetry()
            events = load_perf_events(days=1, log_dir=env.log_dir)
            self.assertTrue(any(ev.get("truncated_eval") is True for ev in events))

            out_override = rt.execute(
                {
                    "surface": "web",
                    "session": "t1",
                    "steps": [{"op": "eval", "code": "'W'.repeat(200)", "maxChars": 40}],
                }
            )
            self.assertIn("... [truncated: showing 40 of 200 chars", out_override)

    def test_e2_t2_05_js_brace_syntax_error_hint(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            with self.assertRaises(SyntaxError) as ctx:
                rt.execute({"code": "if (1 === 1) {\n  let x = 2;\n}"})
            self.assertIn("cua_repl executes Python control flow", str(ctx.exception))

    def test_e2_t2_06_close_cleanup_and_selective_agent_reset(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab_a1 = rt.execute(
                {
                    "agent": "a1",
                    "code": f'let t = await cua.createBrowserTab("headless", "{srv.url("/pricing")}"); return t.tab_id;',
                }
            )
            self.assertIn("a1:t1", tab_a1)
            rt.execute(
                {
                    "agent": "a2",
                    "code": f'let t2 = await cua.createBrowserTab("headless", "{srv.url("/orders")}");',
                }
            )
            # Selective reset of a1 must preserve a2
            reset_out = rt.execute({"reset": True, "agent": "a1"})
            self.assertIn("agent=a1", reset_out)
            a1_state = rt.execute({"agent": "a1", "code": "return await cua.getState();"})
            self.assertNotIn("a1:t1", a1_state)
            a2_state = rt.execute({"agent": "a2", "code": "return await cua.getState();"})
            self.assertIn("a2:t1:TabHandle", a2_state)

            # tab.close() removes handle from cua.handles
            rt.execute({"agent": "a2", "code": "await t2.close();"})
            a2_after = rt.execute({"agent": "a2", "code": "return await cua.getState();"})
            self.assertNotIn("a2:t1:TabHandle", a2_after)


# ============================================================================
# E3: Headless / CDP Browser Tabs
# ============================================================================


@tier_marker("tier1", "cross_platform")
class TestE3HeadlessBrowserTier1(unittest.TestCase):
    def test_e3_t1_01_headless_navigation_and_focus_emulation(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
            snap = tab.snapshot()
            self.assertRegex(snap, r"^# web tab=\S+ group=.*els=\d+ crc=[0-9a-f]+ seq=\d+(?: ms=[\d.]+)?(?:\n|$)")
            self.assertIn("FOCUS_ACTIVE", snap)
            click_out = tab.click("Generate Quote Token").diff()
            self.assertIn("ENT-1000-OK", click_out)

    def test_e3_t1_02_weakref_uid_stability_folding_and_expansion(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/orders"))
            folded = tab.snapshot()
            self.assertIn("+24 rows", folded)
            self.assertNotIn("Inspect #ORD-425", folded)

            # Top-of-DOM toast insertion must not shift table row UIDs
            diff_out = tab.fill("Search orders", "Enterprise").click("Apply Filters").diff()
            diff_lines = [l for l in diff_out.splitlines() if l.startswith(("+", "-", "~"))]
            self.assertLessEqual(len(diff_lines), 12)

            # Target folded row #ORD-425 directly
            ord425 = tab.click("Inspect #ORD-425").fill("Approval note", "Folded OK").click("Confirm Approval").diff()
            self.assertIn("APPROVED #ORD-425", ord425)

            # fullTable=True unfolds all rows
            unfolded = tab.snapshot(full_table=True)
            self.assertIn("Inspect #ORD-425", unfolded)

            # Footer folding on /rental-booking + fullPage=True expansion
            rtab = rt.cua.createBrowserTab("headless", srv.url("/rental-booking"))
            rsnap = rtab.snapshot()
            self.assertIn("# footer:", rsnap)
            rfull = rtab.snapshot(fullPage=True)
            self.assertIn("Investor Relations", rfull)

    def test_e3_t1_03_richtext_contenteditable_replace_and_append(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/editor"))
            out1 = (
                tab.fill("What's happening?", "Draft v1")
                .fill("填写标题", "Editor Title")
                .fill("输入正文描述", "Body v1")
                .diff()
            )
            self.assertNotIn("! errors:", out1)
            out2 = tab.fill("What's happening?", "Draft Line 1\nDraft Line 2").diff()
            self.assertIn('val="Draft Line 1 Draft Line 2"', out2)
            self.assertNotIn("Draft v1Draft", out2)

            out3 = tab.fill("What's happening?", " #tail", append=True).click("Publish Post").diff()
            self.assertIn('PUBLISHED x="Draft Line 1 | Draft Line 2 #tail"', out3)

    def test_e3_t1_04_background_file_upload(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            up_file = env.root / "modal_upload.png"
            up_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
            tab = rt.cua.createBrowserTab("headless", srv.url("/editor"))
            res = tab.upload("Add modal media", str(up_file)).eval(
                "({ bg: document.getElementById('bg-media-status').textContent, "
                "modal: document.getElementById('modal-media-status').textContent })"
            ).diff()
            self.assertNotIn("! errors:", res)
            self.assertIn("BG_NO_MEDIA", res)
            self.assertIn("MODAL_MEDIA:modal_upload.png", res)

    def test_e3_t1_05_strict_csp_and_trusted_types_escalation(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab_none = rt.cua.createBrowserTab("headless", srv.url("/csp/none"))
            v_none = tab_none.evalValue("document.getElementById('csp-none-val').dataset.token")
            self.assertEqual(v_none, "CSP_NONE_42")
            eval_out = tab_none.eval(
                "const v = await Promise.resolve('CSP_NONE_ASYNC'); return v;"
            ).diff()
            self.assertNotIn("! errors:", eval_out)
            self.assertIn("> CSP_NONE_ASYNC", eval_out)

            tab_tt = rt.cua.createBrowserTab("headless", srv.url("/csp/trusted-types"))
            v_tt = tab_tt.evalValue("document.getElementById('tt-status').dataset.tt")
            self.assertEqual(v_tt, "TT_ACTIVE")

    def test_e3_t1_06_cross_origin_oopif_trusted_cdp_input(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/frames"))
            snap = tab.snapshot()
            self.assertIn('iframe "Cross Origin Frame"', snap)
            self.assertIn("[visible, cross-origin]", snap)

            out = (
                tab.fill("Cross Origin Frame", "OOPIF_VALUE_123")
                .press("Enter")
                .wait(50)
                .diff()
            )
            self.assertNotIn("! errors:", out)
            self.assertIn("CHILD_SUBMITTED:cross:OOPIF_VALUE_123", out)

            def _read_frame_inputs() -> tuple[str, str, str]:
                page = rt.browser._tabs[tab.tab_id]._raw_page
                cross_f = next(f for f in page.frames if f.name == "cross-frame")
                same_f = next(f for f in page.frames if f.name == "same-frame")
                return (
                    str(cross_f.evaluate("document.getElementById('child-input').value")),
                    str(cross_f.evaluate("document.getElementById('child-status').textContent")),
                    str(same_f.evaluate("document.getElementById('child-input').value")),
                )

            c_val, c_status, s_val = rt.browser._run_sync(_read_frame_inputs)
            self.assertEqual(c_val, "OOPIF_VALUE_123")
            self.assertEqual(c_status, "CHILD_SUBMITTED:OOPIF_VALUE_123")
            self.assertEqual(s_val, "")

    def test_e3_t1_07_webmcp_macros_layout_audit_and_errors(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            # 1. Native WebMCP on /orders
            otab = rt.cua.createBrowserTab("headless", srv.url("/orders"))
            native_res = otab.callTool(
                "approveOrder",
                {"orderId": 409, "query": "Enterprise", "status": "pending", "priority": True, "tier": "express", "note": "NativeWebMCP"},
            ).diff()
            self.assertIn("APPROVED #ORD-409 (express)", native_res)
            self.assertIn("NativeWebMCP", native_res)

            # 2. Virtual WebMCP macro with {{var}} interpolation
            save_msg = rt.cua.saveMacro(
                "e3_order_macro",
                [
                    {"op": "fill", "uid": "Search orders", "value": "{{customer}}"},
                    {"op": "click", "uid": "Apply Filters"},
                    {"op": "click", "uid": "Inspect #ORD-412"},
                    {"op": "fill", "uid": "Approval note", "value": "{{note}}"},
                    {"op": "click", "uid": "Confirm Approval"},
                ],
                domain="127.0.0.1",
            )
            self.assertIn('name="e3_order_macro"', save_msg)
            v_res = otab.callTool("e3_order_macro", {"customer": "Linear", "note": "VirtualWebMCP"}).diff()
            self.assertIn("APPROVED #ORD-412", v_res)
            self.assertIn("VirtualWebMCP", v_res)

            # 3. layoutAudit() + viewport restore + errors() on /qa-test
            qtab = rt.cua.createBrowserTab("headless", srv.url("/qa-test"))
            qtab.setViewport(900, 700).flush()
            audit = qtab.layoutAudit(widths=[375, 1024], height=812)
            self.assertIn("clean", audit)
            self.assertIn("375", audit["widths"])
            self.assertIn("1024", audit["widths"])
            vp_after = qtab.evalValue("({ w: window.innerWidth, h: window.innerHeight })")
            self.assertEqual(vp_after["w"], 900)

            qtab.click("Trigger Bugs").wait(120).flush()
            errs = qtab.errors()
            kinds = {e.get("kind") for e in errs}
            self.assertIn("console.error", kinds)
            self.assertIn("http", kinds)
            self.assertIn("pageerror", kinds)
            qtab.clearErrors().flush()
            self.assertEqual(qtab.errors(), [])


@tier_marker("tier2", "cross_platform")
class TestE3HeadlessBrowserTier2(unittest.TestCase):
    def test_e3_t2_01_missing_target_vs_optional(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
            err_out = tab.click("#does-not-exist-xyz").diff()
            self.assertIn("! errors: step 1 (click): target not found", err_out)

            opt_out = tab.click("#does-not-exist-xyz", optional=True).click("Generate Quote Token").diff()
            self.assertNotIn("! errors:", opt_out)
            self.assertIn("ENT-1000-OK", opt_out)

    def test_e3_t2_02_unsupported_op_and_missing_target(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            rt.execute({"surface": "web", "mode": "headless", "url": srv.url("/pricing"), "session": "t1"})
            out = rt.execute(
                {
                    "surface": "web",
                    "session": "t1",
                    "steps": [
                        {"op": "teleport", "target": "Generate Quote Token"},
                        {"op": "click"},
                        {"target": "Generate Quote Token"},
                    ],
                }
            )
            self.assertIn("step 1: unsupported op 'teleport'", out)
            self.assertIn("step 2 (click): missing target", out)
            self.assertIn("step 3: missing 'op'", out)

    def test_e3_t2_03_waitfor_timeout_and_bot_challenge_abort(self) -> None:
        from fmu.telemetry import flush_telemetry, load_perf_events

        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
            t_out = tab.waitFor("NEVER_APPEARS_TEXT_XYZ", timeoutMs=150).diff()
            self.assertIn("! errors:", t_out)
            self.assertIn("timed out", t_out.lower())

            # /bot-challenge must abort early instead of waiting the full 10000ms
            bot_tab = rt.cua.createBrowserTab("headless", srv.url("/bot-challenge"))
            t0 = time.perf_counter()
            bot_out = bot_tab.waitFor("DASHBOARD_READY_TARGET", timeoutMs=10000).diff()
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 4.0, f"Bot challenge should abort early, took {elapsed:.2f}s")
            self.assertIn("! errors:", bot_out)
            flush_telemetry()
            events = load_perf_events(days=1, log_dir=env.log_dir)
            self.assertTrue(any("bot_challenge" in (ev.get("escalations") or []) for ev in events))

    def test_e3_t2_04_crashed_tab_recovery_vs_explicit_close(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            snap = rt.execute({"surface": "web", "mode": "headless", "url": srv.url("/pricing"), "session": "t1"})
            self.assertIn("Generate Quote Token", snap)
            # Simulate underlying Playwright browser crash
            rt.browser._browser.close()
            recovered = rt.execute(
                {
                    "surface": "web",
                    "mode": "headless",
                    "session": "t1",
                    "steps": [{"op": "click", "target": "Generate Quote Token"}],
                }
            )
            self.assertNotIn("! errors:", recovered)
            self.assertIn("ENT-1000-OK", recovered)

            # Explicit close removes session
            closed = rt.browser.close_tab("t1")
            self.assertIn("closed", closed)
            self.assertNotIn("t1", rt.browser._tabs)

    def test_e3_t2_05_upload_missing_file_and_oversized_cap(self) -> None:
        from fmu.browser_engine import _build_inline_files_payload

        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            missing_path = str(env.root / "missing_upload.bin")
            items, reason = _build_inline_files_payload([missing_path])
            self.assertEqual(items, [])
            self.assertIn("file not found:", reason)

            big_file = env.root / "too_big.bin"
            big_file.write_bytes(b"A" * (26 * 1024 * 1024))
            items2, reason2 = _build_inline_files_payload([str(big_file)])
            self.assertEqual(items2, [])
            self.assertIn("exceeds the 25 MB inline cap", reason2)

            tab = rt.cua.createBrowserTab("headless", srv.url("/editor"))
            with self.assertRaisesRegex(RuntimeError, "Upload file not found"):
                tab.upload("Add modal media", missing_path).diff()

    def test_e3_t2_06_oopif_offscreen_and_masked_unverifiable(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/frames"))
            # Masked input in cross-origin iframe fails loudly as masked_unverifiable
            with self.assertRaisesRegex(RuntimeError, "cross-origin iframe verification failed.*masked_unverifiable"):
                tab.fill("Masked Secret Frame", "s3cr3t").diff()

            # Out-of-viewport cross-origin iframe target
            with self.assertRaisesRegex(RuntimeError, "outside visible viewport"):
                rt.execute(
                    {
                        "surface": "web",
                        "session": tab.tab_id,
                        "steps": [
                            {
                                "op": "fill",
                                "target": "Offscreen Decoy",
                                "frameSrc": srv.secondary("/frames/input?label=offscreen"),
                                "value": "X",
                            }
                        ],
                    }
                )

    def test_e3_t2_07_query_baseline_preservation_and_mid_batch_nav(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/orders"))
            q0 = tab.snapshot(query="nonexistent_xyz_123")
            self.assertIn("els=0", q0)
            after_q = tab.snapshot(query="")
            self.assertNotIn("= unchanged", after_q)
            self.assertIn("Apply Filters", after_q)

            # Redirect chain: 302 -> meta refresh -> JS replace -> history.replaceState
            rtab = rt.cua.createBrowserTab("headless", srv.url("/redirect/chain"))
            r_out = rtab.waitFor("REDIRECT_CHAIN_OK", timeoutMs=6000).eval("location.pathname + location.search + location.hash").diff()
            self.assertNotIn("! errors:", r_out)
            self.assertIn("/redirect/done?ok=1#fin", r_out)

            # Mid-batch click navigation recovery on /checkout -> /confirmation
            ctab = rt.cua.createBrowserTab("headless", srv.url("/checkout"))
            nav_out = ctab.click("Continue to Confirmation").waitFor("CONFIRMED:ORD-991", timeoutMs=5000).text().diff()
            self.assertNotIn("! errors:", nav_out)
            self.assertIn("CONFIRMED:ORD-991", nav_out)

            # In 1.0.3, a guarded form batch that navigates raises loudly so
            # callers never blindly replay submission; read the receipt separately.
            form = rt.cua.createBrowserTab("headless", srv.url("/forms"))
            with self.assertRaisesRegex(RuntimeError, "Form batch interrupted, completion uncertain"):
                (
                    form.fill("Full Name", "Navigation receipt")
                    .fill("Notes", "x" * 200)
                    .select("Role", "admin")
                    .click("Submit Form")
                    .waitFor("Form Submitted")
                    .text("#form-result")
                    .diff()
                )
            receipt = form.waitFor("Form Submitted").text("#form-result").diff()
            self.assertNotIn("! errors:", receipt)
            self.assertIn('"role": "admin"', receipt)


# ============================================================================
# E4: MV3 Extension Bridge (Real Chromium via RealExtensionBrowser)
# ============================================================================


@tier_marker("tier1", "cross_platform")
class TestE4Mv3ExtensionTier1(unittest.TestCase):
    def test_e4_t1_01_real_mv3_bridge_handshake_and_status(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url=srv.url("/pricing")):
                st = rt.cua.getBridgeStatus()
                self.assertIn("connected=true", st)
                self.assertIn(f"port={env.bridge_port}", st)
                self.assertIn(f"preferredPort={env.bridge_port}", st)

    def test_e4_t1_02_inactive_background_tab_and_tab_group(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url=srv.url("/pricing")) as browser:
                tab = rt.cua.createBrowserTab("extension", srv.url("/orders"), sessionLabel="Docs Group")
                snap = tab.snapshot()
                self.assertIn('bridge="mv3"', snap)
                self.assertIn('group="Docs Group"', snap)
                # User's pre-existing page must stay active in the browser
                user_active = browser.user_page.evaluate("() => document.visibilityState")
                self.assertEqual(user_active, "visible")
                tabs_listing = rt.cua.listTabs()
                self.assertIn('group="Docs Group"', tabs_listing)
                self.assertIn(f"id={tab.id}", tabs_listing)

    def test_e4_t1_03_get_tab_attach_only(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url=srv.url("/pricing")):
                tabs_before = rt.cua.listTabs()
                m = re.search(r"@tab id=(\d+)", tabs_before)
                self.assertIsNotNone(m, tabs_before)
                user_chrome_tid = int(m.group(1))

                # Attach by chromeTabId without opening a new tab or overwriting URL
                attached_by_id = rt.cua.getTab(user_chrome_tid)
                self.assertEqual(attached_by_id.id, user_chrome_tid)
                self.assertIn("/pricing", attached_by_id.url())

                # Attach by domain substring
                attached_by_dom = rt.cua.getTab("127.0.0.1")
                self.assertIn("/pricing", attached_by_dom.url())

    def test_e4_t1_04_user_tab_safe_detach_vs_close_my_tabs(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url=srv.url("/pricing")) as browser:
                tabs_str = rt.cua.listTabs()
                m = re.search(r"@tab id=(\d+)", tabs_str)
                self.assertIsNotNone(m, tabs_str)
                user_cid = int(m.group(1))

                user_handle = rt.cua.getTab(user_cid)
                agent_tab = rt.cua.createBrowserTab("extension", srv.url("/orders"), sessionLabel="Cleanup Group")
                self.assertIn("Enterprise Order Management", agent_tab.snapshot())

                # Closing user-opened tab handle must detach without closing the user tab
                detach_msg = user_handle.close()
                self.assertIn("detached (kept user-opened tab)", detach_msg)
                self.assertFalse(browser.user_page.is_closed())

                # closeMyTabs closes agent-opened tabs while preserving user tab
                close_msg = rt.cua.closeMyTabs()
                self.assertIn("chrome=1", close_msg)
                self.assertFalse(browser.user_page.is_closed())

    def test_e4_t1_05_list_extensions_and_set_extension_enabled(self) -> None:
        with E2EEnv() as env, runtime_session() as rt:
            with _chromium_with_extra_extensions(
                env.bridge_port,
                rt,
                ["FMU Dummy Target One"],
            ):
                ext_text = rt.cua.listExtensions()
                self.assertIn('bridge="mv3"', ext_text)
                self.assertIn("[self]", ext_text)
                self.assertIn("FMU Dummy Target One", ext_text)

                dis_out = rt.cua.setExtensionEnabled("FMU Dummy Target One", False)
                self.assertIn("enabled=false", dis_out)
                disabled_only = rt.cua.listExtensions({"enabled": False})
                self.assertIn("FMU Dummy Target One", disabled_only)

                en_out = rt.cua.setExtensionEnabled("FMU Dummy Target One", True)
                self.assertIn("enabled=true", en_out)

    def test_e4_t1_06_silent_agent_download_and_collision_suffix(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank"):
                tab = rt.cua.createBrowserTab("extension", srv.url("/pricing"))
                _trigger_extension_download(rt, tab, srv.url("/download/csv"), "e2e-report.csv")
                dls = _wait_for_downloads(rt.browser._ext_bridge, min_count=1)
                self.assertGreaterEqual(len(dls), 1, f"Expected download in {env.download_dir}")
                first_path = Path(dls[0]["path"])
                self.assertTrue(first_path.is_file())
                self.assertEqual(first_path.parent.resolve(), env.download_dir.resolve())
                self.assertIn("1,alpha,ok", first_path.read_text(encoding="utf-8"))

                # Second download with identical filename gets collision suffix (1)
                _trigger_extension_download(rt, tab, srv.url("/download/csv"), "e2e-report.csv")
                dls2 = _wait_for_downloads(rt.browser._ext_bridge, min_count=2)
                self.assertGreaterEqual(len(dls2), 2)
                second_path = Path(dls2[1]["path"])
                self.assertTrue(second_path.is_file())
                self.assertNotEqual(first_path, second_path)
                self.assertIn("(1)", second_path.name)


@tier_marker("tier2", "cross_platform")
class TestE4Mv3ExtensionTier2(unittest.TestCase):
    def test_e4_t2_01_disconnected_fail_fast_no_headless_downgrade(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            self.assertFalse(rt.browser.extension_connected)
            failing_requests = [
                {"surface": "web", "mode": "extension", "url": "http://127.0.0.1:1/pricing"},
                {"surface": "web", "mode": "chrome", "requireExtension": True, "url": "http://127.0.0.1:1/pricing"},
                {"surface": "web", "chromeTabId": 4242},
                {"listExtensions": True},
                {"setExtensionEnabled": {"id": "abc", "enabled": False}},
                {"surface": "browser", "mode": "chrome", "url": "https://example.org/login"},
            ]
            for req in failing_requests:
                with self.assertRaises(RuntimeError) as ctx:
                    rt.execute(req)
                self.assertIn("MV3 extension not connected on ws://127.0.0.1:", str(ctx.exception))
            self.assertEqual(len(rt.browser._tabs), 0)

    def test_e4_t2_02_windows_reserved_and_traversal_download_sanitization(self) -> None:
        from fmu.platform import get_platform_backend
        from fmu.platform.windows.paths import WindowsBrowserPaths

        # 1. Verify Windows NTFS reserved-name, illegal-char, and traversal sanitization across ALL platforms
        win_bp = WindowsBrowserPaths()
        reserved_names = (
            ["CON", "PRN", "AUX", "NUL"]
            + [f"COM{i}" for i in range(1, 10)]
            + [f"LPT{i}" for i in range(1, 10)]
        )
        for rname in reserved_names:
            for variant in (rname, rname.lower(), f"{rname}.txt", f"{rname.lower()}.tar.gz"):
                cleaned = win_bp.sanitize_download_filename(variant)
                stem = cleaned.split(".", 1)[0].upper()
                self.assertNotIn(stem, set(reserved_names), f"Reserved name leaked for {variant!r}: {cleaned!r}")
                self.assertTrue(cleaned)

        for dirty in (
            "../../evil.csv",
            r"C:\evil\..\secret.txt",
            'bad<>:"/\\|?*name.txt',
            "trailing.dot. ",
            "...",
            "",
        ):
            cleaned = win_bp.sanitize_download_filename(dirty)
            self.assertNotIn("..", cleaned)
            self.assertFalse(any(ch in cleaned for ch in '<>:"/\\|?*'))
            self.assertFalse(cleaned.endswith((".", " ")))
            self.assertTrue(cleaned)

        # 2. Verify active platform backend sanitizes path traversal, control chars, and degenerate names
        bp = get_platform_backend().browser_paths
        self.assertEqual(bp.sanitize_download_filename("../../evil.csv"), "evil.csv")
        self.assertEqual(bp.sanitize_download_filename(r"C:\evil\..\secret.txt"), "secret.txt")
        self.assertEqual(bp.sanitize_download_filename("bad\x00\x1f\x7fname.txt"), "badname.txt")
        for degen in ("", ".", "..", "   "):
            self.assertEqual(bp.sanitize_download_filename(degen), "download")
        if sys.platform == "win32":
            self.assertEqual(bp.sanitize_download_filename("CON.txt"), "_CON.txt")

        # 3. Real MV3 Chromium browser download capture + traversal/reserved confinement into env.download_dir
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank"):
                self.assertEqual(rt.browser._ext_bridge._sanitize_download_filename("../../evil.csv"), "evil.csv")
                tab = rt.cua.createBrowserTab("extension", srv.url("/pricing"))
                _trigger_extension_download(rt, tab, srv.url("/download/reserved?name=../../traversal-safe.txt"))
                dls = _wait_for_downloads(rt.browser._ext_bridge, min_count=1)
                self.assertGreaterEqual(len(dls), 1)
                trav_path = Path(dls[0]["path"])
                self.assertTrue(trav_path.is_file())
                self.assertEqual(trav_path.parent.resolve(), env.download_dir.resolve())
                self.assertNotIn("/", trav_path.name)
                self.assertNotIn("\\", trav_path.name)
                self.assertTrue(trav_path.name.endswith("traversal-safe.txt"), trav_path.name)

                _trigger_extension_download(rt, tab, srv.url("/download/reserved?name=CON.txt"))
                dls2 = _wait_for_downloads(rt.browser._ext_bridge, min_count=2)
                self.assertGreaterEqual(len(dls2), 2)
                saved_path = Path(dls2[1]["path"])
                self.assertTrue(saved_path.is_file())
                self.assertEqual(saved_path.parent.resolve(), env.download_dir.resolve())
                self.assertEqual(saved_path.name, bp.sanitize_download_filename("CON.txt"))
                if sys.platform == "win32":
                    self.assertNotEqual(saved_path.stem.upper(), "CON")

    def test_e4_t2_03_self_disable_protection(self) -> None:
        with E2EEnv() as env, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank"):
                exts = rt.browser.list_extensions()
                self.assertGreaterEqual(len(exts), 1)
                self_ext_id = rt.browser._ext_self_id or exts[0]["id"]
                with self.assertRaises(RuntimeError) as ctx:
                    rt.cua.setExtensionEnabled(self_ext_id, False)
                self.assertIn("Refusing to disable the active Faster Mac Use bridge extension", str(ctx.exception))

    def test_e4_t2_04_ambiguous_missing_extension_and_non_bool_enabled(self) -> None:
        with E2EEnv() as env, runtime_session() as rt:
            with _chromium_with_extra_extensions(
                env.bridge_port,
                rt,
                ["FMU Ambiguous Helper A", "FMU Ambiguous Helper B"],
            ):
                with self.assertRaises(RuntimeError) as ctx_amb:
                    rt.cua.setExtensionEnabled("FMU Ambiguous Helper", False)
                self.assertIn("Multiple Chrome extensions match", str(ctx_amb.exception))

                with self.assertRaises(RuntimeError) as ctx_miss:
                    rt.cua.setExtensionEnabled("NonExistentExt_999", True)
                self.assertIn("No Chrome extension found", str(ctx_miss.exception))

                with self.assertRaises(ValueError):
                    rt.cua.setExtensionEnabled("FMU Ambiguous Helper A", "yes")  # type: ignore[arg-type]

                with self.assertRaises(ValueError):
                    rt.cua.setExtensionEnabled("", True)

    def test_e4_t2_05_closed_tab_explicit_error(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank") as browser:
                tab = rt.cua.createBrowserTab("extension", srv.url("/pricing"))
                chrome_tid = int(tab.id)
                browser.service_worker.evaluate("async id => await chrome.tabs.remove(id)", chrome_tid)
                time.sleep(0.2)

                with self.assertRaises(RuntimeError):
                    rt.cua.getTab(chrome_tid)

                with self.assertRaises(RuntimeError) as ctx_rpc:
                    rt.browser._ext_bridge.call_rpc("executeBatch", {"tabId": chrome_tid, "steps": []})
                self.assertTrue(
                    "closed" in str(ctx_rpc.exception).lower() or "does not exist" in str(ctx_rpc.exception).lower(),
                    str(ctx_rpc.exception),
                )

    def test_e4_t2_06_oversized_download_rejection(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank"):
                tab = rt.cua.createBrowserTab("extension", srv.url("/download/oversized?html=1"))
                tab.click("Download 26MB").wait(400).flush()
                # Upstream v0.9+ streams 26MB downloads via chunked transfer instead of rejecting them.
                self.assertGreaterEqual(len(rt.browser._ext_bridge.recent_downloads), 1)

            # Verify bridge server directly rejects >50 MiB inline saveAgentDownload payloads
            port = rt.browser.bridge_port
            ws = _ws_connect_localhost(port)
            try:
                oversized_b64 = base64.b64encode(b"Z" * (50 * 1024 * 1024 + 1024)).decode("ascii")
                _ws_send_masked_text(
                    ws,
                    json.dumps(
                        {
                            "type": "saveAgentDownload",
                            "reqId": 99,
                            "filename": "huge.bin",
                            "dataBase64": oversized_b64,
                            "url": srv.url("/download/oversized"),
                        }
                    ),
                )
                ack = json.loads(_ws_recv_text(ws))
                self.assertEqual(ack["type"], "saveAgentDownloadAck")
                self.assertFalse(ack["ok"])
                self.assertIn("52428800 byte limit", ack["error"])
            finally:
                ws.close()

    def test_e4_t2_07_port_conflict_fallback_reason(self) -> None:
        occupied_port = allocate_free_port()
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        holder.bind(("127.0.0.1", occupied_port))
        holder.listen(1)
        try:
            with E2EEnv(env_overrides={"FMU_BRIDGE_PORT": str(occupied_port)}), runtime_session() as rt:
                st = rt.cua.getBridgeStatus()
                self.assertIn(f"preferredPort={occupied_port}", st)
                self.assertNotIn(f"port={occupied_port} ", st)
                self.assertIn('fallbackReason="', st)
        finally:
            holder.close()


# ============================================================================
# E6: Web Screenshot, Diff & OCR (Cross-Platform Subset)
# ============================================================================


@tier_marker("tier1", "cross_platform")
class TestE6WebScreenshotDiffTier1(unittest.TestCase):
    def test_e6_t1_01_viewport_and_full_page_png_screenshot(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/qa-test"))
            vp_path = env.root / "vp.png"
            fp_path = env.root / "fp.png"

            out_vp = tab.screenshotValue(str(vp_path))
            out_fp = tab.screenshotValue(str(fp_path), fullPage=True)
            self.assertTrue(Path(out_vp).is_file())
            self.assertTrue(Path(out_fp).is_file())
            vw, vh = _png_dimensions(vp_path)
            fw, fh = _png_dimensions(fp_path)
            self.assertGreater(vw, 0)
            self.assertGreater(fw, 0)
            self.assertGreater(fh, vh)

    def test_e6_t1_04_crc32_delta_reader(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
            snap = tab.snapshot()
            self.assertIn("crc=", snap)
            unchanged = tab.diff()
            self.assertIn("= unchanged (crc=", unchanged)

            mutated = tab.click("Generate Quote Token").diff()
            self.assertNotIn("= unchanged", mutated)
            delta_lines = [l for l in mutated.splitlines() if l.startswith(("+", "~", "-"))]
            self.assertTrue(any("ENT-1000-OK" in l for l in delta_lines))

    def test_e6_t1_05_bounds_box_geometry(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            out = rt.execute(
                {
                    "surface": "web",
                    "mode": "headless",
                    "url": srv.url("/pricing"),
                    "bounds": True,
                }
            )
            self.assertRegex(out.splitlines()[0], r"\bvp=\d+x\d+")
            elem_lines = [l for l in out.splitlines() if l.startswith("@u")]
            self.assertTrue(elem_lines, out)
            self.assertTrue(any(re.search(r" box=-?\d+,-?\d+,\d+,\d+$", l) for l in elem_lines), out)

    def test_e6_t1_06_major_route_swap_auto_snapshot(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/orders"))
            self.assertIn("Enterprise Order Management", tab.snapshot())

            nav_out = tab.goto(srv.url("/pricing")).diff()
            self.assertIn("Generate Quote Token", nav_out)
            # Route swap auto-snapshot emits full element lines (not noisy '-' removals for all 30 rows)
            removed_lines = [l for l in nav_out.splitlines() if l.startswith("- ")]
            self.assertEqual(removed_lines, [])


@tier_marker("tier2", "cross_platform")
class TestE6WebScreenshotDiffTier2(unittest.TestCase):
    def test_e6_t2_02_invalid_or_reserved_screenshot_path_error(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
            blocker = env.root / "file_not_dir"
            blocker.write_text("x", encoding="utf-8")
            bad_path = blocker / "shot.png"

            out = tab.screenshot(str(bad_path)).diff()
            self.assertIn("! errors: step 1 (screenshot):", out)

    def test_e6_t2_04_screenshot_value_failure_raises(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
            blocker = env.root / "not_a_dir"
            blocker.write_text("x", encoding="utf-8")
            with self.assertRaises((RuntimeError, OSError)):
                tab.screenshotValue(str(blocker / "fail.png"))

    def test_e6_t2_05_full_page_height_cap(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/qa-test"))
            scroll_h = tab.evalValue("document.body.style.minHeight = '20000px'; document.documentElement.scrollHeight;")
            self.assertGreaterEqual(int(scroll_h), 20000)

            shot_path = env.root / "capped_full.png"
            tab.screenshotValue(str(shot_path), fullPage=True)
            _, img_h = _png_dimensions(shot_path)
            self.assertLessEqual(img_h, 16384)
            self.assertGreaterEqual(img_h, 16000)

    def test_e6_t2_06_ocr_false_suppression(self) -> None:
        from fmu.telemetry import flush_telemetry, load_perf_events

        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            out = rt.execute(
                {
                    "surface": "web",
                    "mode": "headless",
                    "url": srv.url("/canvas"),
                    "ocr": False,
                }
            )
            self.assertNotIn("@ocr", out)
            flush_telemetry()
            events = load_perf_events(days=1, log_dir=env.log_dir)
            self.assertTrue(events)
            self.assertEqual(events[-1]["timings_ms"]["ocr"], 0.0)


# ============================================================================
# E7: Web Concurrency, Session Isolation & Guard Contracts
# ============================================================================


@tier_marker("tier1", "cross_platform")
class TestE7WebConcurrencyTier1(unittest.TestCase):
    def test_e7_t1_01_execute_parallel_web_swarm(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            out = rt.execute(
                {
                    "parallel": [
                        {
                            "agent": "swarm-orders",
                            "code": (
                                f'let tab = await cua.createBrowserTab("headless", "{srv.url("/orders")}");\n'
                                'await tab.fill("Search orders", "Enterprise");\n'
                                'await tab.click("Apply Filters");'
                            ),
                        },
                        {
                            "agent": "swarm-pricing",
                            "code": (
                                f'let tab = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");\n'
                                'await tab.click("Generate Quote Token");'
                            ),
                        },
                    ]
                }
            )
            self.assertIn("=== [swarm-orders] ===", out)
            self.assertIn('Filtered: query="Enterprise"', out)
            self.assertIn("=== [swarm-pricing] ===", out)
            self.assertIn("ENT-1000-OK", out)

            p_state = rt.execute({"agent": "swarm-pricing", "code": "return await cua.getState();"})
            self.assertIn("swarm-pricing:t1:TabHandle", p_state)

    def test_e7_t1_02_get_cursors_multi_cursor_isolation(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            rt.execute(
                {
                    "parallel": [
                        {
                            "agent": "cur-a",
                            "code": (
                                f'let t = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");\n'
                                'await t.moveCursor("Generate Quote Token");'
                            ),
                        },
                        {
                            "agent": "cur-b",
                            "code": (
                                f'let t = await cua.createBrowserTab("headless", "{srv.url("/orders")}");\n'
                                'await t.click("Apply Filters");'
                            ),
                        },
                    ]
                }
            )
            cursors = rt.execute({"getCursors": True})
            self.assertIn("# cursors count=2", cursors)
            self.assertIn('agent="cur-a" surface=web', cursors)
            self.assertIn('agent="cur-b" surface=web', cursors)

    def test_e7_t1_03_session_registry_scoping_and_foreign_tabs(self) -> None:
        from fmu.sessions import CallerIdentity, SessionRegistry

        reg = SessionRegistry()
        id_codex = CallerIdentity("Codex", 1001, 500, "proj-one")
        id_claude = CallerIdentity("Claude", 1002, 600, "proj-two")
        c1 = reg.client_for(id_codex)
        c2 = reg.client_for(id_claude)
        self.assertEqual(c1.short_id, "codex1")
        self.assertEqual(c2.short_id, "claude1")
        self.assertNotEqual(c1.color, c2.color)

        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            out1 = rt.execute_for_client(
                {
                    "mode": "headless",
                    "url": srv.url("/pricing"),
                    "steps": [{"op": "click", "target": "Generate Quote Token"}],
                },
                id_codex,
            )
            out2 = rt.execute_for_client(
                {
                    "mode": "headless",
                    "url": srv.url("/orders"),
                },
                id_claude,
            )
            self.assertIn("ENT-1000-OK", out1)
            self.assertIn("Enterprise Order Management", out2)

            sessions_json = json.loads(rt.execute({"agentSessions": {"format": "json"}}))
            ids = {s["id"] for s in sessions_json}
            self.assertIn("codex1", ids)
            self.assertIn("claude1", ids)

            # Closing codex1's tabs must leave claude1's tabs intact
            rt.execute_for_client({"closeMyTabs": True}, id_codex)
            sessions_after = {s["id"]: s["tabs"] for s in json.loads(rt.execute({"agentSessions": {"format": "json"}}))}
            self.assertEqual(sessions_after["codex1"], 0)
            self.assertEqual(sessions_after["claude1"], 1)

    def test_e7_t1_05_selective_per_agent_reset(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            rt.execute(
                {
                    "parallel": [
                        {
                            "agent": "agent-alpha",
                            "code": f'let t = await cua.createBrowserTab("headless", "{srv.url("/pricing")}"); await t.click("Generate Quote Token");',
                        },
                        {
                            "agent": "agent-beta",
                            "code": f'let t = await cua.createBrowserTab("headless", "{srv.url("/orders")}"); await t.click("Apply Filters");',
                        },
                    ]
                }
            )
            r_out = rt.execute({"reset": True, "agent": "agent-beta"})
            self.assertIn("agent=agent-beta", r_out)
            cursors = rt.execute({"getCursors": True})
            self.assertNotIn('agent="agent-beta"', cursors)
            self.assertIn('agent="agent-alpha"', cursors)


@tier_marker("tier2", "cross_platform")
class TestE7WebConcurrencyTier2(unittest.TestCase):
    def test_e7_t2_01_execute_parallel_partial_failure_isolation(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            out = rt.execute(
                {
                    "parallel": [
                        {"agent": "bad-agent", "code": "await cua.nonExistentMethod();"},
                        {
                            "agent": "good-agent",
                            "code": (
                                f'let t = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");\n'
                                'await t.click("Generate Quote Token");'
                            ),
                        },
                    ]
                }
            )
            self.assertIn("=== [bad-agent] ===", out)
            self.assertIn("! error: AttributeError", out)
            self.assertIn("=== [good-agent] ===", out)
            self.assertIn("ENT-1000-OK", out)

    def test_e7_t2_02_execute_parallel_empty_batch(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            self.assertEqual(rt.execute({"parallel": []}), "# parallel tasks=0")

    def test_e7_t2_04_background_intrusion_guard_invalid_and_unstarted(self) -> None:
        from guard import BackgroundIntrusionGuard

        for bad_hz in (0, -5.0):
            with self.assertRaises(ValueError):
                BackgroundIntrusionGuard(hz=bad_hz)

        unstarted = BackgroundIntrusionGuard()
        rep = unstarted.stop()
        self.assertFalse(rep.focus_monitored)
        self.assertFalse(rep.passed_background_invariant)

    def test_e7_t2_05_cross_agent_close_my_tabs_refusal(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url=srv.url("/pricing")) as browser:
                rt.execute(
                    {
                        "agent": "agent-a",
                        "code": f'let ta = await cua.createBrowserTab("extension", "{srv.url("/orders")}");',
                    }
                )
                rt.execute(
                    {
                        "agent": "agent-b",
                        "code": f'let tb = await cua.createBrowserTab("extension", "{srv.url("/editor")}");',
                    }
                )
                close_a = rt.execute({"agent": "agent-a", "closeMyTabs": True})
                self.assertIn("chrome=1", close_a)
                tabs_left = rt.cua.listTabs()
                self.assertIn("/editor", tabs_left)
                self.assertFalse(browser.user_page.is_closed())

    def test_e7_t2_06_concurrent_cli_daemon_requests(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            def _call(payload: dict[str, Any]) -> str:
                res = run_cli(json.dumps(payload), env=env, timeout=45.0)
                if res.returncode != 0:
                    raise AssertionError(f"CLI exited {res.returncode}: {res.stderr}")
                return res.stdout

            try:
                with ThreadPoolExecutor(max_workers=3) as pool:
                    f1 = pool.submit(
                        _call,
                        {
                            "agent": "c1",
                            "code": f'let t = await cua.createBrowserTab("headless", "{srv.url("/pricing")}"); await t.click("Generate Quote Token");',
                        },
                    )
                    f2 = pool.submit(
                        _call,
                        {
                            "agent": "c2",
                            "code": f'let t = await cua.createBrowserTab("headless", "{srv.url("/orders")}"); await t.click("Inspect #ORD-409");',
                        },
                    )
                    f3 = pool.submit(
                        _call,
                        {
                            "agent": "c3",
                            "code": f'let t = await cua.createBrowserTab("headless", "{srv.url("/editor")}"); await t.fill("填写标题", "Conc3");',
                        },
                    )
                    r1, r2, r3 = f1.result(), f2.result(), f3.result()
                self.assertIn("ENT-1000-OK", r1)
                self.assertIn("Approve #ORD-409", r2)
                self.assertIn("Conc3", r3)
            finally:
                run_cli("--shutdown", env=env)


# ============================================================================
# E8: Lifecycle, Stop/Resume, Daemon IPC, Telemetry & Replay
# ============================================================================


@tier_marker("tier1", "cross_platform")
class TestE8LifecycleTelemetryReplayTier1(unittest.TestCase):
    def test_e8_t1_01_stop_and_resume_lifecycle(self) -> None:
        with E2EEnv() as env:
            st0 = run_cli("--status", env=env)
            self.assertEqual(st0.returncode, 0)
            self.assertIn("stopped=false", st0.stdout)

            stop_res = run_cli("--stop", env=env)
            self.assertEqual(stop_res.returncode, 0)
            self.assertIn("stopped=true", stop_res.stdout)
            self.assertTrue(env.stop_file.is_file())

            st1 = run_cli("--status", env=env)
            self.assertIn("stopped=true", st1.stdout)

            res_res = run_cli("--resume", env=env)
            self.assertEqual(res_res.returncode, 0)
            self.assertIn("stopped=false", res_res.stdout)
            self.assertFalse(env.stop_file.exists())

        with E2EEnv() as env, runtime_session() as rt:
            s_out = rt.cua.stop("manual test stop")
            self.assertIn("stopped=true", s_out)
            self.assertTrue(env.stop_file.is_file())
            r_out = rt.cua.resume()
            self.assertIn("stopped=false", r_out)
            self.assertFalse(env.stop_file.exists())

    def test_e8_t1_02_warm_daemon_spawn_reuse_and_shutdown(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            try:
                r1 = run_cli(
                    json.dumps(
                        {"code": f'let tab = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");'}
                    ),
                    env=env,
                )
                self.assertEqual(r1.returncode, 0, r1.stderr)
                self.assertIn("Generate Quote Token", r1.stdout)

                # Separate CLI process must reuse the `tab` REPL handle on the warm daemon
                r2 = run_cli(json.dumps({"code": 'await tab.click("Generate Quote Token");'}), env=env)
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertIn("ENT-1000-OK", r2.stdout)
            finally:
                sd = run_cli("--shutdown", env=env)
                self.assertEqual(sd.returncode, 0, sd.stderr)
                self.assertIn("# fmu daemon stopped", sd.stdout)

    def test_e8_t1_03_telemetry_jsonl_and_perf_report(self) -> None:
        from fmu.telemetry import flush_telemetry, load_perf_events

        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            rt.execute(
                {
                    "surface": "web",
                    "mode": "headless",
                    "url": srv.url("/pricing") + "?secret=MY_SECRET_TOKEN",
                    "session": "t1",
                }
            )
            rt.execute(
                {
                    "surface": "web",
                    "session": "t1",
                    "steps": [{"op": "click", "target": "Generate Quote Token"}],
                }
            )
            flush_telemetry()

            jsonl_files = list(env.log_dir.glob("perf-*.jsonl"))
            self.assertTrue(jsonl_files)
            events = load_perf_events(days=7, log_dir=env.log_dir)
            self.assertGreaterEqual(len(events), 2)

            md_res = run_cli("--perf", "7", env=env)
            self.assertEqual(md_res.returncode, 0, md_res.stderr)
            self.assertIn("# fmu-perf window=7d", md_res.stdout)

            js_res = run_cli("--perf", "7", "--json", env=env)
            self.assertEqual(js_res.returncode, 0, js_res.stderr)
            summary = json.loads(js_res.stdout)
            self.assertGreaterEqual(summary["total_calls"], 2)
            self.assertIn("diff_or_unchanged_ratio", summary["tokens"])
            self.assertTrue(summary["recommendations"])

            clr_res = run_cli("--perf", "--clear", env=env)
            self.assertEqual(clr_res.returncode, 0, clr_res.stderr)
            self.assertIn("# fmu-perf cleared=", clr_res.stdout)
            self.assertEqual(list(env.log_dir.glob("perf-*.jsonl")), [])

    def test_e8_t1_04_sanitize_url_target_and_error(self) -> None:
        from fmu.telemetry import sanitize_error, sanitize_url_target

        self.assertEqual(
            sanitize_url_target("https://user:pass@app.example.com:8443/v1/orders?token=abc#sec"),
            "app.example.com:8443/v1/orders",
        )
        self.assertEqual(sanitize_url_target("file:///Users/alice/secret.html"), "file://<local>")
        self.assertEqual(sanitize_url_target("about:blank"), "about:blank")

        posix_err = sanitize_error("Failed reading /Users/alice/Documents/key.pem and /tmp/secret.sock")
        self.assertNotIn("/Users/alice", posix_err)
        self.assertNotIn("/tmp/secret.sock", posix_err)
        self.assertIn("<path>", posix_err)

        sec_err = sanitize_error(
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123456789 "
            "password=hunter2 otp=998877 cvv=411"
        )
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", sec_err)
        self.assertNotIn("hunter2", sec_err)
        self.assertNotIn("998877", sec_err)
        self.assertIn("<redacted-secret>", sec_err)
        self.assertIn("<redacted>", sec_err)

        visa = "4242" + "-4242-" + "4242-4242"
        card_err = sanitize_error(f"declined card={visa} ts=1763960000000")
        self.assertNotIn("4242", card_err)
        self.assertIn("<redacted-card>", card_err)
        self.assertIn("1763960000000", card_err)

    def test_e8_t1_05_fmu_trace_and_replay_html_svg(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            try:
                r1 = run_cli(
                    json.dumps({"surface": "web", "mode": "headless", "url": srv.url("/pricing"), "session": "t1"}),
                    env=env,
                )
                self.assertEqual(r1.returncode, 0, r1.stderr)
                r2 = run_cli(
                    json.dumps(
                        {
                            "surface": "web",
                            "mode": "headless",
                            "session": "t1",
                            "steps": [{"op": "click", "target": "Generate Quote Token"}],
                        }
                    ),
                    env=env,
                )
                self.assertEqual(r2.returncode, 0, r2.stderr)
            finally:
                run_cli("--shutdown", env=env)

            self.assertTrue(env.trace_path.is_file())
            trace_lines = [json.loads(l) for l in env.trace_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertGreaterEqual(len(trace_lines), 2)
            self.assertTrue(all(rec["req"].get("bounds") is True for rec in trace_lines))

            html_out = env.root / "replay.html"
            svg_out = env.root / "replay.svg"
            rh = run_cli("replay", str(env.trace_path), "-o", str(html_out), env=env)
            self.assertEqual(rh.returncode, 0, rh.stderr)
            self.assertIn("# fmu-replay out=", rh.stdout)
            html_txt = html_out.read_text(encoding="utf-8")
            self.assertIn("<!doctype html>", html_txt)
            self.assertIn("<svg", html_txt)

            rs = run_cli("replay", str(env.trace_path), "-o", str(svg_out), env=env)
            self.assertEqual(rs.returncode, 0, rs.stderr)
            svg_txt = svg_out.read_text(encoding="utf-8")
            self.assertIn("<svg", svg_txt)
            self.assertIn("<animate ", svg_txt)

    def test_e8_t1_06_prefs_and_live_view_persistence(self) -> None:
        from fmu.prefs import load_prefs, prefs_path

        with E2EEnv() as env, E2EFixtureServer() as srv:
            self.assertEqual(prefs_path(), env.prefs_path)
            self.assertEqual(load_prefs(), {})
            env.prefs_path.write_text(json.dumps({"liveView": False, "custom": 1}), encoding="utf-8")
            os.utime(env.prefs_path, (time.time() + 2, time.time() + 2))
            loaded = load_prefs()
            self.assertEqual(loaded.get("liveView"), False)
            self.assertEqual(loaded.get("custom"), 1)

            env.prefs_path.write_text(json.dumps({"liveView": True, "custom": 2}), encoding="utf-8")
            os.utime(env.prefs_path, (time.time() + 4, time.time() + 4))
            loaded2 = load_prefs()
            self.assertEqual(loaded2.get("liveView"), True)
            self.assertEqual(loaded2.get("custom"), 2)

            # Verify FMU_HOME/prefs.json fallback when FMU_PREFS is unset, and subprocess CLI round-trip
            home_prefs = env.home / "prefs.json"
            home_prefs.write_text(json.dumps({"liveView": False, "theme": "compact"}), encoding="utf-8")
            prev_fmu_prefs = os.environ.pop("FMU_PREFS", None)
            try:
                self.assertEqual(prefs_path(), home_prefs)
                self.assertEqual(load_prefs().get("theme"), "compact")
                os.environ["FMU_PREFS"] = str(env.prefs_path)
                self.assertEqual(prefs_path(), env.prefs_path)
            finally:
                if prev_fmu_prefs is not None:
                    os.environ["FMU_PREFS"] = prev_fmu_prefs

            cli_res = run_cli(
                json.dumps({"surface": "web", "mode": "headless", "url": srv.url("/pricing")}),
                env=env,
            )
            self.assertEqual(cli_res.returncode, 0, cli_res.stderr)
            self.assertIn("Generate Quote Token", cli_res.stdout)


@tier_marker("tier2", "cross_platform")
class TestE8LifecycleTelemetryReplayTier2(unittest.TestCase):
    def test_e8_t2_01_stop_gate_rejection_across_surfaces(self) -> None:
        from fmu.stop_control import interruptible_sleep

        with E2EEnv() as env, E2EFixtureServer() as srv:
            run_cli("--stop", env=env)
            self.assertTrue(env.stop_file.is_file())

            # CLI JSON action rejected
            cli_rej = run_cli(
                json.dumps({"surface": "web", "mode": "headless", "url": srv.url("/pricing")}),
                env=env,
            )
            self.assertEqual(cli_rej.returncode, 0)
            self.assertIn("Error: [USER_STOPPED]", cli_rej.stdout)

            # Control queries remain permitted while stopped
            st_res = run_cli("--status", env=env)
            self.assertEqual(st_res.returncode, 0)
            self.assertIn("stopped=true", st_res.stdout)

            # MCP tools/call returns isError=True for action, isError=False for control queries
            with McpStdioClient(env=env) as mcp:
                mcp.initialize()
                rej_mcp = mcp.call_tool({"surface": "web", "mode": "headless", "url": srv.url("/pricing")})
                self.assertTrue(rej_mcp["result"]["isError"])
                self.assertIn("Error: [USER_STOPPED]", rej_mcp["result"]["content"][0]["text"])

                ctrl_mcp = mcp.call_tool({"bridgeStatus": True})
                self.assertFalse(ctrl_mcp["result"]["isError"])
                tabs_mcp = mcp.call_tool({"listTabs": True})
                self.assertFalse(tabs_mcp["result"]["isError"])
                perf_mcp = mcp.call_tool({"perfReport": True})
                self.assertFalse(perf_mcp["result"]["isError"])

            # Runtime parallel + interruptible_sleep + TabHandle rejected while stopped
            with runtime_session() as rt:
                self.assertIn("Error: [USER_STOPPED]", rt.execute({"parallel": [{"agent": "a", "code": "1 + 1"}]}))
                tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
                self.assertIn("Error: [USER_STOPPED]", tab.initial_state)
                self.assertIn("stopped=true", rt.cua.getStatus())
                t0 = time.perf_counter()
                slept = interruptible_sleep(5.0)
                self.assertFalse(slept)
                self.assertLess(time.perf_counter() - t0, 0.5)
                res_msg = rt.cua.resume()
                self.assertIn("stopped=false", res_msg)

    def test_e8_t2_02_fmu_log_disable_and_malformed_jsonl(self) -> None:
        from fmu.replay import load_trace
        from fmu.telemetry import flush_telemetry, load_perf_events, record_perf_event

        with E2EEnv(env_overrides={"FMU_LOG": "0"}) as env:
            record_perf_event({"surface": "web", "target": "x", "timings_ms": {"total": 1.0}}, sync=True)
            flush_telemetry()
            self.assertEqual(list(env.log_dir.glob("perf-*.jsonl")), [])

        with E2EEnv() as env:
            pfile = env.log_dir / "perf-2099-01-01.jsonl"
            pfile.write_text(
                "\n"
                "{malformed json\n"
                '["not-a-dict"]\n'
                '{"surface":"web","timings_ms":{"total":12.5}}\n',
                encoding="utf-8",
            )
            loaded_perf = load_perf_events(days=36500, log_dir=env.log_dir)
            self.assertEqual(len(loaded_perf), 1)
            self.assertEqual(loaded_perf[0]["surface"], "web")

            tfile = env.root / "bad_trace.jsonl"
            tfile.write_text(
                "\n"
                "not-json\n"
                '{"ts":"2026-01-01T00:00:00Z","req":{"url":"x"},"out":"# web tab=t1","ms":5.0}\n',
                encoding="utf-8",
            )
            loaded_tr = load_trace(tfile)
            self.assertEqual(len(loaded_tr), 1)

    def test_e8_t2_03_fmu_replay_error_cases(self) -> None:
        with E2EEnv() as env:
            trace = env.root / "sample.jsonl"
            trace.write_text('{"ts":"2026-01-01T00:00:00Z","req":{"url":"x"},"out":"# web tab=t1","ms":5.0}\n', encoding="utf-8")

            # Self-overwrite refusal
            ow = run_cli("replay", str(trace), "-o", str(trace), env=env)
            self.assertEqual(ow.returncode, 1)
            self.assertIn("overwrite the input trace", ow.stderr)

            # Empty trace error
            empty = env.root / "empty.jsonl"
            empty.write_text("", encoding="utf-8")
            emp_res = run_cli("replay", str(empty), env=env)
            self.assertEqual(emp_res.returncode, 1)
            self.assertIn("No replayable records", emp_res.stderr)

            # Missing file error
            miss_res = run_cli("replay", str(env.root / "missing.jsonl"), env=env)
            self.assertEqual(miss_res.returncode, 1)

            # Bad args (missing -o target)
            bad_args = run_cli("replay", str(trace), "-o", env=env)
            self.assertEqual(bad_args.returncode, 2)
            self.assertIn("Usage: fmu replay", bad_args.stderr)

    def test_e8_t2_04_duplicate_daemon_file_lock_exclusion(self) -> None:
        with E2EEnv() as env:
            cmd = [sys.executable, str(BIN_FMU), "--daemon"]
            if sys.platform != "win32":
                cmd.append(str(env.runtime_sock))
            p1 = env.track_process(
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env.env,
                                 creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            )
            try:
                # Wait for first daemon readiness
                deadline = time.perf_counter() + 10.0
                ready = False
                while time.perf_counter() < deadline:
                    st = run_cli(json.dumps({"bridgeStatus": True}), env=env)
                    if st.returncode == 0 and "# fmu-web bridge" in st.stdout:
                        ready = True
                        break
                    time.sleep(0.05)
                self.assertTrue(ready)

                # Second --daemon must exit quickly without clobbering the active daemon
                dup = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env.env,
                    timeout=5.0,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
                self.assertEqual(dup.returncode, 0)
                self.assertIsNone(p1.poll(), "Primary daemon must stay running after duplicate attempt")
            finally:
                run_cli("--shutdown", env=env)
                try:
                    p1.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    p1.kill()

    def test_e8_t2_05_corrupt_prefs_recovery(self) -> None:
        from fmu.prefs import load_prefs

        with E2EEnv() as env:
            env.prefs_path.write_text("{corrupt json!!!", encoding="utf-8")
            os.utime(env.prefs_path, (time.time() + 1, time.time() + 1))
            self.assertEqual(load_prefs(), {})

            env.prefs_path.write_text('["not", "a", "dict"]', encoding="utf-8")
            os.utime(env.prefs_path, (time.time() + 3, time.time() + 3))
            self.assertEqual(load_prefs(), {})

    def test_e8_t2_06_telemetry_windows_path_redaction(self) -> None:
        from fmu.telemetry import sanitize_error

        samples = [
            r'Failed opening C:\Users\Alice Smith\AppData\Local\Temp\secret.json',
            r'UNC failure at \\fileserver\corp-share\private\credentials.txt',
            r'Mixed sep D:/Work Spaces/my repo\id_rsa failed',
        ]
        for raw in samples:
            cleaned = sanitize_error(raw)
            self.assertNotIn("Alice Smith", cleaned, f"Leaked Windows username: {cleaned!r}")
            self.assertNotIn("secret.json", cleaned, f"Leaked Windows filename: {cleaned!r}")
            self.assertNotIn("fileserver", cleaned, f"Leaked UNC server: {cleaned!r}")
            self.assertNotIn("id_rsa", cleaned, f"Leaked mixed-sep path: {cleaned!r}")
            self.assertIn("<path>", cleaned)

        long_msg = "err " + ("X" * 400)
        self.assertLessEqual(len(sanitize_error(long_msg)), 220)


# ============================================================================
# Tier 3: Cross-Feature Pairwise Combinations
# ============================================================================


@tier_marker("tier3", "cross_platform")
class TestTier3CrossFeature(unittest.TestCase):
    def test_t3_01_e3_e6_mobile_layout_audit_fullpage_and_diff(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("headless", srv.url("/qa-test"))
            tab.setViewport(375, 812, mobile=True).flush()
            audit = tab.layoutAudit(widths=[375, 1024], height=812)
            self.assertIn("375", audit["widths"])

            shot = env.root / "qa_mobile_full.png"
            tab.screenshotValue(str(shot), fullPage=True)
            w, h = _png_dimensions(shot)
            self.assertEqual(w, 375)
            self.assertGreater(h, 812)

            diff_out = tab.click("Trigger Bugs").diff()
            self.assertIn("Triggered", diff_out)

    def test_t3_02_e3_e4_hybrid_mv3_and_headless_coexistence_then_disconnect(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            browser = RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank")
            with browser:
                ext_tab = rt.cua.createBrowserTab("extension", srv.url("/orders"), sessionLabel="HybridExt")
                hl_tab = rt.cua.createBrowserTab("headless", srv.url("/pricing"))
                self.assertIn('bridge="mv3"', ext_tab.snapshot())
                self.assertIn("Generate Quote Token", hl_tab.snapshot())

                listing = rt.cua.listTabs()
                self.assertIn('group="HybridExt"', listing)
                self.assertIn('bridge="playwright"', listing)

            # Extension disconnected after RealExtensionBrowser exit
            deadline = time.perf_counter() + 3.0
            while rt.browser.extension_connected and time.perf_counter() < deadline:
                time.sleep(0.05)
            self.assertFalse(rt.browser.extension_connected)

            # mode="chrome" external URL must fail fast; headless keeps working
            with self.assertRaises(RuntimeError):
                rt.cua.createBrowserTab("chrome", "https://example.org/auth")
            hl_after = hl_tab.click("Generate Quote Token").diff()
            self.assertIn("ENT-1000-OK", hl_after)

    def test_t3_03_e1_e8_cli_trace_warm_daemon_perf_and_replay(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            try:
                for req in (
                    {"surface": "web", "mode": "headless", "url": srv.url("/orders"), "session": "t1"},
                    {"surface": "web", "mode": "headless", "session": "t1", "steps": [{"op": "fill", "target": "Search orders", "value": "Enterprise"}, {"op": "click", "target": "Apply Filters"}]},
                    {"surface": "web", "mode": "headless", "session": "t1", "steps": [{"op": "click", "target": "Inspect #ORD-409"}]},
                ):
                    res = run_cli(json.dumps(req), env=env)
                    self.assertEqual(res.returncode, 0, res.stderr)

                perf_res = run_cli("--perf", "7", "--json", env=env)
                self.assertEqual(perf_res.returncode, 0, perf_res.stderr)
                perf_data = json.loads(perf_res.stdout)
                self.assertGreaterEqual(perf_data["total_calls"], 3)

                html_out = env.root / "t3_replay.html"
                svg_out = env.root / "t3_replay.svg"
                self.assertEqual(run_cli("replay", str(env.trace_path), "-o", str(html_out), env=env).returncode, 0)
                self.assertEqual(run_cli("replay", str(env.trace_path), "-o", str(svg_out), env=env).returncode, 0)
                self.assertIn("<!doctype html>", html_out.read_text(encoding="utf-8"))
                self.assertIn("<animate ", svg_out.read_text(encoding="utf-8"))
            finally:
                sd = run_cli("--shutdown", env=env)
                self.assertEqual(sd.returncode, 0, sd.stderr)

    def test_t3_04_e4_e8_mv3_reserved_download_and_sanitized_telemetry(self) -> None:
        from fmu.platform.windows.paths import WindowsBrowserPaths
        from fmu.telemetry import flush_telemetry, load_perf_events

        self.assertEqual(WindowsBrowserPaths().sanitize_download_filename("../../CON.txt"), "_CON.txt")

        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank"):
                tab = rt.cua.createBrowserTab("extension", srv.url("/pricing") + "?api_key=LEAKED_SECRET")
                _trigger_extension_download(rt, tab, srv.url("/download/reserved?name=../../CON.txt"))
                dls = _wait_for_downloads(rt.browser._ext_bridge, min_count=1)
                self.assertGreaterEqual(len(dls), 1)
                saved = Path(dls[0]["path"])
                self.assertTrue(saved.is_file())
                self.assertEqual(saved.parent.resolve(), env.download_dir.resolve())
                self.assertNotIn("/", saved.name)
                self.assertNotIn("\\", saved.name)
                self.assertTrue(saved.name.endswith("CON.txt"), saved.name)
                if sys.platform == "win32":
                    self.assertNotEqual(saved.stem.upper(), "CON")

                flush_telemetry()
                raw_logs = "\n".join(p.read_text(encoding="utf-8") for p in env.log_dir.glob("perf-*.jsonl"))
                self.assertNotIn("LEAKED_SECRET", raw_logs)
                events = load_perf_events(days=1, log_dir=env.log_dir)
                self.assertTrue(events)

    def test_t3_05_e2_e8_repl_wait_interrupted_by_concurrent_stop(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            rt.execute({"code": f'let tab = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");'})

            def _trigger_stop() -> None:
                time.sleep(0.15)
                run_cli("--stop", env=env)

            stopper = threading.Thread(target=_trigger_stop, daemon=True)
            stopper.start()
            t0 = time.perf_counter()
            out = rt.execute({"code": 'await tab.wait(2000).click("Generate Quote Token");'})
            elapsed = time.perf_counter() - t0
            stopper.join(timeout=2.0)

            self.assertIn("Error: [USER_STOPPED]", out)
            self.assertLess(elapsed, 1.0, f"Stop interruption took too long: {elapsed:.2f}s")

            rt.cua.resume()
            resumed_out = rt.execute({"code": 'await tab.click("Generate Quote Token");'})
            self.assertIn("ENT-1000-OK", resumed_out)

    def test_t3_06_e1_e3_mcp_tools_call_strict_csp_and_error(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            try:
                with McpStdioClient(env=env) as mcp:
                    mcp.initialize()
                    ok_call = mcp.call_tool(
                        {
                            "surface": "web",
                            "mode": "headless",
                            "url": srv.url("/csp/none"),
                            "session": "mcp1",
                            "steps": [{"op": "eval", "code": "document.getElementById('csp-none-val').textContent"}],
                        }
                    )
                    self.assertFalse(ok_call["result"]["isError"])
                    self.assertIn("CSP_NONE_READY", ok_call["result"]["content"][0]["text"])

                    err_call = mcp.call_tool(
                        {
                            "surface": "web",
                            "mode": "headless",
                            "session": "mcp1",
                            "steps": [{"op": "click", "target": "#missing-mcp-btn"}],
                        }
                    )
                    self.assertIn("! errors: step 1 (click): target not found", err_call["result"]["content"][0]["text"])
                    self.assertTrue(err_call["result"]["isError"])
            finally:
                run_cli("--shutdown", env=env)

    def test_t3_07_e2_e7_web_parallel_repl_cursors_and_tracker(self) -> None:
        with E2EEnv(), E2EFixtureServer() as srv, runtime_session() as rt:
            par_out = rt.execute(
                {
                    "parallel": [
                        {
                            "agent": "web-a",
                            "code": (
                                f'let t = await cua.createBrowserTab("headless", "{srv.url("/orders")}");\n'
                                'await t.fill("Search orders", "Linear");\n'
                                'await t.click("Apply Filters");'
                            ),
                        },
                        {
                            "agent": "web-b",
                            "code": (
                                f'let t = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");\n'
                                'await t.moveCursor("Generate Quote Token").click("Generate Quote Token");'
                            ),
                        },
                    ]
                }
            )
            self.assertIn("=== [web-a] ===", par_out)
            self.assertIn('query="Linear"', par_out)
            self.assertIn("=== [web-b] ===", par_out)
            self.assertIn("ENT-1000-OK", par_out)

            cursors = rt.cua.getCursors()
            self.assertIn('agent="web-a" surface=web', cursors)
            self.assertIn('agent="web-b" surface=web', cursors)

    def test_t3_08_e5_e4_e7_multi_agent_browser_swarm_isolation(self) -> None:
        from fmu.sessions import CallerIdentity

        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url="about:blank"):
                ident_a = CallerIdentity("Codex", 2001, 111, "swarm-alpha")
                ident_b = CallerIdentity("Claude", 2002, 222, "swarm-beta")

                with ThreadPoolExecutor(max_workers=2) as pool:
                    fa = pool.submit(
                        rt.execute_for_client,
                        {
                            "mode": "extension",
                            "url": srv.url("/orders"),
                            "steps": [{"op": "fill", "target": "Search orders", "value": "Alpha"}],
                        },
                        ident_a,
                    )
                    fb = pool.submit(
                        rt.execute_for_client,
                        {
                            "mode": "extension",
                            "url": srv.url("/pricing"),
                            "steps": [
                                {"op": "click", "target": "Generate Quote Token"},
                                {"op": "waitFor", "text": "ENT-1000-OK", "timeoutMs": 3000},
                            ],
                        },
                        ident_b,
                    )
                    out_a, out_b = fa.result(), fb.result()

                self.assertIn("Alpha", out_a)
                self.assertIn("ENT-1000-OK", out_b)

                # Agent A closing its tabs must not touch Agent B's MV3 tab
                rt.execute_for_client({"closeMyTabs": True}, ident_a)
                tabs_now = rt.cua.listTabs()
                self.assertNotIn("/orders", tabs_now)
                self.assertIn("/pricing", tabs_now)


# ============================================================================
# Tier 4: Real-World Multi-Step End-to-End Workflows
# ============================================================================


@tier_marker("tier4", "cross_platform")
class TestTier4Workflows(unittest.TestCase):
    def test_t4_wf03_multi_agent_web_order_and_pricing_swarm(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            po_file = env.root / "signed_po.txt"
            po_file.write_text("PO-2026-APPROVED", encoding="utf-8")

            with runtime_session() as rt:
                par_out = rt.execute(
                    {
                        "parallel": [
                            {
                                "agent": "orders-agent",
                                "code": (
                                    f'let ot = await cua.createBrowserTab("headless", "{srv.url("/orders")}");\n'
                                    'await ot.click("Inspect #ORD-409");\n'
                                    f'await ot.upload("Attach signed PO", "{po_file.as_posix()}");\n'
                                    'await ot.callTool("approveOrder", {orderId: 409, query: "Enterprise", status: "pending", priority: true, tier: "express", note: "SwarmPO"});'
                                ),
                            },
                            {
                                "agent": "pricing-agent",
                                "code": (
                                    f'let pt = await cua.createBrowserTab("headless", "{srv.url("/pricing")}");\n'
                                    'let audit = pt.layoutAudit({widths: [375, 1024]});\n'
                                    'await pt.click("Generate Quote Token");\n'
                                    'return JSON.stringify(audit);'
                                ),
                            },
                        ]
                    }
                )
                self.assertIn("=== [orders-agent] ===", par_out)
                self.assertIn("APPROVED #ORD-409 (express)", par_out)
                self.assertIn("SwarmPO", par_out)
                self.assertIn("=== [pricing-agent] ===", par_out)
                self.assertIn("ENT-1000-OK", par_out)

                cursors = rt.cua.getCursors()
                self.assertIn("# cursors count=2", cursors)
                close_res = rt.cua.closeMyTabs({"all": True})
                self.assertIn("playwright=2", close_res)

    def test_t4_wf04_full_dev_qa_audit_to_replay_via_mcp(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv:
            shot_path = env.root / "wf04_qa.png"
            try:
                with McpStdioClient(env=env) as mcp:
                    init_r = mcp.initialize()
                    self.assertEqual(init_r["result"]["serverInfo"]["name"], "faster-mac-use")
                    tools_r = mcp.request("tools/list")
                    self.assertTrue(any(t["name"] == "cua" for t in tools_r["result"]["tools"]))

                    r_qa = mcp.call_tool(
                        {
                            "code": (
                                f'let qt = await cua.createBrowserTab("headless", "{srv.url("/qa-test")}");\n'
                                'await qt.setViewport(375, 812, {mobile: true});\n'
                                'let aud = qt.layoutAudit({widths: [375, 768]});\n'
                                'await qt.click("Trigger Bugs").wait(120);\n'
                                'let errs = qt.errors();\n'
                                f'let sp = await qt.screenshotValue("{shot_path.as_posix()}");\n'
                                'return JSON.stringify({clean: aud["clean"], errCount: errs.length, sp: sp});'
                            )
                        }
                    )
                    self.assertFalse(r_qa["result"]["isError"])
                    qa_txt = r_qa["result"]["content"][0]["text"]
                    self.assertIn("Triggered", qa_txt)
                    self.assertTrue(shot_path.is_file())
                    _png_dimensions(shot_path)

                    r_perf = mcp.call_tool({"perfReport": {"days": 7, "format": "json"}})
                    self.assertFalse(r_perf["result"]["isError"])
                    perf_obj = json.loads(r_perf["result"]["content"][0]["text"])
                    self.assertGreaterEqual(perf_obj["total_calls"], 1)

                    r_close = mcp.call_tool({"closeMyTabs": True})
                    self.assertFalse(r_close["result"]["isError"])
            finally:
                sd = run_cli("--shutdown", env=env)
                self.assertEqual(sd.returncode, 0)

            self.assertTrue(env.trace_path.is_file())
            html_out = env.root / "wf04.html"
            svg_out = env.root / "wf04.svg"
            self.assertEqual(run_cli("replay", str(env.trace_path), "-o", str(html_out), env=env).returncode, 0)
            self.assertEqual(run_cli("replay", str(env.trace_path), "-o", str(svg_out), env=env).returncode, 0)
            self.assertIn("<!doctype html>", html_out.read_text(encoding="utf-8"))
            self.assertIn("<animate ", svg_out.read_text(encoding="utf-8"))

    def test_t4_wf05_real_chromium_mv3_extension_session_lifecycle(self) -> None:
        with E2EEnv() as env, E2EFixtureServer() as srv, runtime_session() as rt:
            with RealExtensionBrowser(bridge_port=env.bridge_port, runtime=rt, user_url=srv.url("/pricing")) as browser:
                # 1. Confirm bridge connected
                self.assertIn("connected=true", rt.cua.getBridgeStatus())

                # 2. Capture user tab ID for preservation check
                user_tabs = rt.cua.listTabs()
                m = re.search(r"@tab id=(\d+)", user_tabs)
                self.assertIsNotNone(m, user_tabs)
                user_cid = int(m.group(1))
                user_handle = rt.cua.getTab(user_cid)

                # 3. Open agent tab in "QA Session" group on strict CSP -> eval
                csp_tab = rt.cua.createBrowserTab("extension", srv.url("/csp/none"), sessionLabel="QA Session")
                csp_snap = csp_tab.snapshot()
                self.assertIn('bridge="mv3"', csp_snap)
                self.assertIn('group="QA Session"', csp_snap)
                self.assertEqual(csp_tab.evalValue("document.getElementById('csp-none-val').dataset.token"), "CSP_NONE_42")
                self.assertEqual(
                    csp_tab.evalValue("const x = await Promise.resolve('CSP_MV3_OK'); return x;"),
                    "CSP_MV3_OK",
                )

                # 4. Navigate to /frames and interact with cross-origin OOPIF
                csp_tab.goto(srv.url("/frames")).flush()
                frame_out = csp_tab.fill("Cross Origin Frame", "WF05_OOPIF").press("Enter").wait(50).diff()
                self.assertIn("CHILD_SUBMITTED:cross:WF05_OOPIF", frame_out)

                # 5. Trigger download capture to FMU_DOWNLOAD_DIR
                _trigger_extension_download(rt, csp_tab, srv.url("/download/csv"), "wf05-export.csv")
                dls = _wait_for_downloads(rt.browser._ext_bridge, min_count=1)
                self.assertGreaterEqual(len(dls), 1)
                self.assertTrue(Path(dls[0]["path"]).is_file())
                self.assertEqual(Path(dls[0]["path"]).parent.resolve(), env.download_dir.resolve())

                # 6. Detach user tab (must preserve it), then closeMyTabs() closes only agent tab
                detach_out = user_handle.close()
                self.assertIn("detached (kept user-opened tab)", detach_out)
                self.assertFalse(browser.user_page.is_closed())

                closed_out = rt.cua.closeMyTabs()
                self.assertIn("chrome=1", closed_out)
                self.assertFalse(browser.user_page.is_closed())


if __name__ == "__main__":
    unittest.main()
