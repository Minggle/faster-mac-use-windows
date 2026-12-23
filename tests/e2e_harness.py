# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Shared cross-platform E2E harness, fixture servers, real browser launchers, and Win32 GUI helpers."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from email.parser import BytesParser
from email.policy import default as _email_default_policy
import html as html_mod
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, unquote, urlparse
import urllib.request

try:
    import pytest as _pytest
except ImportError:
    _pytest = None  # type: ignore[assignment]


TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
SRC_DIR = ROOT / "src"
FIXTURES_DIR = TESTS_DIR / "fixtures"
BIN_FMU = ROOT / "bin" / "fmu"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_bench_handler_cls() -> type[BaseHTTPRequestHandler]:
    try:
        from benchmarks.test_app_server import _BenchHandler

        return _BenchHandler
    except ImportError:
        bench_file = ROOT / "benchmarks" / "test_app_server.py"
        spec = importlib.util.spec_from_file_location("_fmu_bench_app_server", bench_file)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load BenchWebServer module at {bench_file}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod._BenchHandler


_BenchHandler = _load_bench_handler_cls()


def tier_marker(tier: str, *platforms: str) -> Callable[[Any], Any]:
    """Apply pytest tier/platform markers when pytest is installed; no-op under unittest/python3."""
    valid_tiers = {"tier1", "tier2", "tier3", "tier4"}
    if tier not in valid_tiers:
        raise ValueError(f"Invalid E2E tier {tier!r}; expected one of {sorted(valid_tiers)}")

    def _decorator(obj: Any) -> Any:
        if _pytest is None:
            return obj
        marked = getattr(_pytest.mark, tier)(obj)
        for plat in platforms:
            if plat:
                marked = getattr(_pytest.mark, plat)(marked)
        return marked

    return _decorator


def allocate_free_port(host: str = "127.0.0.1") -> int:
    """Bind an ephemeral TCP port on loopback and release it immediately."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def browser_fixture_headless() -> bool:
    """Real extensions work in new headless Chromium; visible fixtures opt in."""
    return os.environ.get("FMU_INTERACTIVE_TEST_DESKTOP") != "1" or (
        sys.platform.startswith("linux")
        and not os.environ.get("DISPLAY")
        and not os.environ.get("WAYLAND_DISPLAY")
    )


def make_runtime() -> Any:
    """Instantiate FasterMacUseRuntime cleanly."""
    from fmu.cua_runtime import FasterMacUseRuntime

    return FasterMacUseRuntime()


@contextmanager
def runtime_session() -> Iterator[Any]:
    """Context manager creating a FasterMacUseRuntime and always shutting it down."""
    rt = make_runtime()
    try:
        yield rt
    finally:
        rt.shutdown()


def get_unsupported_error_type() -> type[BaseException]:
    """Resolve UnsupportedBackgroundControlError from fmu.platform.base (fails loudly if absent)."""
    try:
        from fmu.platform.base import UnsupportedBackgroundControlError
    except ImportError as exc:
        raise AssertionError(
            "UnsupportedBackgroundControlError must be defined in fmu.platform.base"
        ) from exc
    if not (isinstance(UnsupportedBackgroundControlError, type) and issubclass(UnsupportedBackgroundControlError, BaseException)):
        raise AssertionError("UnsupportedBackgroundControlError is not an Exception subclass")
    return UnsupportedBackgroundControlError


class E2EEnv:
    """Hermetic isolation context manager for E2E tests across POSIX and Windows."""

    _MANAGED_KEYS = (
        "FMU_HOME",
        "FMU_TAB_LEDGER",
        "FMU_PREFS",
        "FMU_LOG",
        "FMU_LOG_DIR",
        "FMU_TRACE",
        "FMU_STOP_FILE",
        "FMU_DOWNLOAD_DIR",
        "FMU_MACROS_DIR",
        "FMU_BRIDGE_PORT",
        "FMU_RUNTIME_SOCK",
        "FMU_RUNTIME_ADDR",
        "FMU_AX_SOCK",
        "FMU_MENUBAR",
        "FMU_PREVIEW",
        "FMU_HUD",
        "FMU_CDP_URL",
        "FMU_USE_EXTENSION",
    )

    def __init__(
        self,
        *,
        env_overrides: dict[str, str | None] | None = None,
        prefix: str = "fmu-e2e-",
    ) -> None:
        self._overrides = dict(env_overrides or {})
        self._prefix = prefix
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._saved_env: dict[str, str | None] = {}
        self._tracked_procs: list[subprocess.Popen[Any]] = []

        self.root: Path = Path()
        self.home: Path = Path()
        self.prefs_path: Path = Path()
        self.log_dir: Path = Path()
        self.trace_path: Path = Path()
        self.stop_file: Path = Path()
        self.download_dir: Path = Path()
        self.macros_dir: Path = Path()
        self.bridge_port: int = 0
        self.daemon_port: int = 0
        self.runtime_sock: Path = Path()
        self.runtime_addr: str = ""

    def __enter__(self) -> E2EEnv:
        self._tmpdir = tempfile.TemporaryDirectory(prefix=self._prefix)
        self.root = Path(self._tmpdir.name)
        self.home = self.root / "home"
        self.prefs_path = self.root / "prefs.json"
        self.log_dir = self.root / "logs"
        self.trace_path = self.root / "trace.jsonl"
        self.stop_file = self.root / "stop.json"
        self.download_dir = self.root / "downloads"
        self.macros_dir = self.root / "macros"

        for d in (self.home, self.log_dir, self.download_dir, self.macros_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.bridge_port = allocate_free_port()
        self.daemon_port = allocate_free_port()
        self.runtime_sock = self.root / "runtime.sock"
        self.runtime_addr = f"127.0.0.1:{self.daemon_port}"

        desired: dict[str, str | None] = {
            "FMU_HOME": str(self.home),
            "FMU_TAB_LEDGER": str(self.home / "agent-tabs.json"),
            "FMU_PREFS": str(self.prefs_path),
            "FMU_LOG": "1",
            "FMU_LOG_DIR": str(self.log_dir),
            "FMU_TRACE": str(self.trace_path),
            "FMU_STOP_FILE": str(self.stop_file),
            "FMU_DOWNLOAD_DIR": str(self.download_dir),
            "FMU_MACROS_DIR": str(self.macros_dir),
            "FMU_BRIDGE_PORT": str(self.bridge_port),
            "FMU_MENUBAR": "0",
            "FMU_PREVIEW": "0",
            "FMU_HUD": "0",
            "FMU_CDP_URL": None,
            "FMU_AX_SOCK": None,
        }
        if sys.platform == "win32":
            desired["FMU_RUNTIME_ADDR"] = self.runtime_addr
            desired["FMU_RUNTIME_SOCK"] = None
        else:
            desired["FMU_RUNTIME_SOCK"] = str(self.runtime_sock)
            desired["FMU_RUNTIME_ADDR"] = None

        for k, v in self._overrides.items():
            desired[k] = v

        all_keys = set(self._MANAGED_KEYS) | set(desired.keys())
        self._saved_env = {k: os.environ.get(k) for k in all_keys}

        for k, v in desired.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)

        return self

    def track_process(self, proc: subprocess.Popen[Any]) -> subprocess.Popen[Any]:
        self._tracked_procs.append(proc)
        return proc

    @property
    def env(self) -> dict[str, str]:
        return dict(os.environ)

    def _shutdown_daemon_if_running(self) -> None:
        sock_val = os.environ.get("FMU_RUNTIME_SOCK", "").strip()
        addr_val = os.environ.get("FMU_RUNTIME_ADDR", "").strip()
        payload = b'{"shutdown_daemon": true, "force": true}\n'

        if sock_val and sys.platform != "win32" and hasattr(socket, "AF_UNIX"):
            sock_path = Path(sock_val)
            if sock_path.exists():
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    s.settimeout(1.5)
                    s.connect(str(sock_path))
                    s.sendall(payload)
                    try:
                        s.recv(1024)
                    except OSError:
                        pass
                except OSError:
                    pass
                finally:
                    s.close()

        if addr_val:
            fmu_home = os.environ.get("FMU_HOME", "").strip()
            local_app = os.environ.get("LOCALAPPDATA", "").strip()
            if fmu_home:
                state_dir = Path(fmu_home).expanduser()
            elif local_app:
                state_dir = Path(local_app) / "fmu"
            else:
                state_dir = Path.home() / ".fmu"

            m_hp = re.fullmatch(r"(127\.0\.0\.1|localhost):(\d+)", addr_val, re.IGNORECASE)
            if m_hp:
                bind_host = "127.0.0.1" if m_hp.group(1).lower() == "localhost" else m_hp.group(1)
                bind_port = int(m_hp.group(2))
                disc_name = f"runtime-{bind_port}.port.json" if bind_port > 0 else "runtime.port.json"
                discovery_file = state_dir / disc_name
            else:
                bind_host = "127.0.0.1"
                bind_port = 0
                discovery_file = Path(addr_val).expanduser()

            host = bind_host
            port = bind_port
            token = ""
            if discovery_file.is_file():
                try:
                    disc_data = json.loads(discovery_file.read_text(encoding="utf-8"))
                    if isinstance(disc_data, dict):
                        host = str(disc_data.get("host") or bind_host)
                        port = int(disc_data.get("port") or 0)
                        token = str(disc_data.get("token") or "")
                except (OSError, ValueError, TypeError):
                    port = 0

            if port > 0:
                wire_obj: dict[str, Any] = {"shutdown_daemon": True, "force": True}
                if token:
                    wire_obj["_fmu_token"] = token
                tcp_payload = (json.dumps(wire_obj) + "\n").encode("utf-8")
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    s.settimeout(1.5)
                    s.connect((host or "127.0.0.1", port))
                    s.sendall(tcp_payload)
                    try:
                        s.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    try:
                        s.recv(1024)
                    except OSError:
                        pass
                except OSError:
                    pass
                finally:
                    s.close()

        if sys.platform == "darwin":
            ax_candidates: list[Path] = []
            ax_env = os.environ.get("FMU_AX_SOCK", "").strip()
            if ax_env:
                ax_candidates.append(Path(ax_env).expanduser())
            if self.home:
                ax_candidates.append(self.home / "fmu-ax.sock")
            seen_ax: set[str] = set()
            for ax_p in ax_candidates:
                ax_str = str(ax_p)
                if not ax_str or ax_str == "/tmp/fmu-ax.sock" or ax_str in seen_ax:
                    continue
                seen_ax.add(ax_str)
                if ax_p.exists() or Path(f"{ax_str}.bin").exists():
                    subprocess.run(
                        ["pkill", "-f", f"fmu-ax --daemon {ax_str}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                    for p in (ax_p, Path(f"{ax_str}.bin")):
                        try:
                            p.unlink(missing_ok=True)
                        except OSError:
                            pass

    def _cleanup_tracked_processes(self) -> None:
        for proc in reversed(self._tracked_procs):
            if proc.poll() is not None:
                continue
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            except Exception:
                pass
        self._tracked_procs.clear()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        try:
            self._shutdown_daemon_if_running()
        finally:
            self._cleanup_tracked_processes()
            for k, prev in self._saved_env.items():
                if prev is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = prev
            self._saved_env.clear()
            if self._tmpdir is not None:
                try:
                    self._tmpdir.cleanup()
                except OSError:
                    shutil.rmtree(self._tmpdir.name, ignore_errors=True)
                self._tmpdir = None


def _parse_multipart_or_form(
    content_type: str, body: bytes
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    fields: dict[str, Any] = {}
    files: list[dict[str, Any]] = []
    ct_lower = content_type.lower()

    if "application/json" in ct_lower:
        try:
            parsed = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                return parsed, files
        except ValueError:
            pass
        return {"raw": body.decode("utf-8", errors="replace")}, files

    if "multipart/form-data" in ct_lower:
        raw_msg = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
            + body
        )
        msg = BytesParser(policy=_email_default_policy).parsebytes(raw_msg)
        if msg.is_multipart():
            for part in msg.iter_parts():
                cd = part.get("Content-Disposition", "")
                name_m = re.search(r'name="([^"]+)"', cd)
                fname_m = re.search(r'filename="([^"]*)"', cd)
                field_name = name_m.group(1) if name_m else "unknown"
                payload = part.get_payload(decode=True) or b""
                if fname_m is not None:
                    files.append(
                        {
                            "field": field_name,
                            "filename": fname_m.group(1),
                            "size": len(payload),
                        }
                    )
                else:
                    val = payload.decode("utf-8", errors="replace")
                    if field_name in fields:
                        prev = fields[field_name]
                        if isinstance(prev, list):
                            prev.append(val)
                        else:
                            fields[field_name] = [prev, val]
                    else:
                        fields[field_name] = val
        return fields, files

    parsed_qs = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    for k, vals in parsed_qs.items():
        fields[k] = vals[0] if len(vals) == 1 else vals
    return fields, files


def _make_e2e_handler() -> type[BaseHTTPRequestHandler]:
    class _E2EHandler(_BenchHandler):
        def _send_bytes(
            self,
            status: int,
            raw: bytes,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _send_html(
            self,
            body: str,
            *,
            status: int = 200,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self._send_bytes(status, body.encode("utf-8"), "text/html; charset=utf-8", extra_headers)

        def _origins(self) -> tuple[str, str]:
            port = self.server.server_address[1]
            primary = getattr(self.server, "_e2e_primary_url", f"http://127.0.0.1:{port}")
            secondary = getattr(self.server, "_e2e_secondary_url", f"http://localhost:{port}")
            return primary, secondary

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query, keep_blank_values=True)
            _, secondary_url = self._origins()

            if path == "/forms":
                body = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>FMU E2E Multi-Field Form</title></head>
<body>
  <h1>E2E Intake Form</h1>
  <form id="e2e-form" action="/forms/submit" method="post" enctype="multipart/form-data">
    <div><label for="f-name">Full Name</label>
      <input id="f-name" name="name" aria-label="Full Name" placeholder="Full Name" type="text" value=""></div>
    <div><label for="f-secret">Access Passphrase</label>
      <input id="f-secret" name="secret" aria-label="Access Passphrase" type="password" value=""></div>
    <div><label for="f-notes">Notes</label>
      <textarea id="f-notes" name="notes" aria-label="Notes"></textarea></div>
    <div><label for="f-role">Role</label>
      <select id="f-role" name="role" aria-label="Role">
        <option value="viewer">Viewer</option>
        <option value="editor">Editor</option>
        <option value="admin">Admin</option>
      </select></div>
    <div><label><input id="f-agree" name="agree" type="checkbox" value="yes" aria-label="Accept Terms"> Accept Terms</label></div>
    <div>
      <label><input id="f-plan-free" name="plan" type="radio" value="free" aria-label="Plan Free" checked> Plan Free</label>
      <label><input id="f-plan-pro" name="plan" type="radio" value="pro" aria-label="Plan Pro"> Plan Pro</label>
    </div>
    <div><input id="f-disabled" name="disabled_field" aria-label="Disabled Field" value="LOCKED_DISABLED" disabled></div>
    <div><input id="f-readonly" name="readonly_field" aria-label="Readonly Field" value="LOCKED_READONLY" readonly></div>
    <div><label for="f-file">Attachment</label>
      <input id="f-file" name="attachment" aria-label="Attachment" type="file"></div>
    <button id="f-submit" type="submit">Submit Form</button>
  </form>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/download/csv":
                csv_data = b"id,name,status\n1,alpha,ok\n2,beta,ok\n"
                self._send_bytes(
                    200,
                    csv_data,
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="e2e-report.csv"'},
                )
                return

            if path == "/download/reserved":
                raw_name = unquote((qs.get("name") or ["CON.txt"])[0])
                payload = f"RESERVED_NAME_PAYLOAD:{raw_name}\n".encode("utf-8")
                self._send_bytes(
                    200,
                    payload,
                    "application/octet-stream",
                    {"Content-Disposition": f'attachment; filename="{raw_name}"'},
                )
                return

            if path == "/download/blob":
                body = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Blob Download Fixture</title></head>
<body>
  <h1>Blob Download</h1>
  <a id="blob-dl-link" download="blob-export.txt" href="#">Download Blob Link</a>
  <button id="blob-dl-btn" type="button">Trigger Dynamic Blob</button>
  <script>
    const staticBlob = new Blob(["FMU_BLOB_EXPORT_DATA\\n"], { type: "text/plain" });
    document.getElementById("blob-dl-link").href = URL.createObjectURL(staticBlob);
    document.getElementById("blob-dl-btn").addEventListener("click", () => {
      const dynBlob = new Blob(["FMU_DYNAMIC_BLOB_DATA\\n"], { type: "text/plain" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(dynBlob);
      a.download = "blob-export.txt";
      document.body.appendChild(a);
      a.click();
      a.remove();
    });
  </script>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/download/post":
                body = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>POST Download Fixture</title></head>
<body>
  <h1>POST Download</h1>
  <form method="post" action="/download/post-file">
    <input type="hidden" name="report" value="q4">
    <button id="post-dl-btn" type="submit">Download via POST</button>
  </form>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/download/oversized":
                if (qs.get("html") or [""])[0] == "1":
                    self._send_html(
                        '<!doctype html><html><body><a id="oversized-link" href="/download/oversized">Download 26MB</a></body></html>'
                    )
                    return
                default_size = 26 * 1024 * 1024
                try:
                    total_bytes = max(1, min(32 * 1024 * 1024, int((qs.get("bytes") or [default_size])[0])))
                except ValueError:
                    total_bytes = default_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", 'attachment; filename="oversized-26mb.bin"')
                self.send_header("Content-Length", str(total_bytes))
                self.end_headers()
                chunk = b"X" * 65536
                remaining = total_bytes
                try:
                    while remaining > 0:
                        to_write = chunk if remaining >= len(chunk) else chunk[:remaining]
                        self.wfile.write(to_write)
                        remaining -= len(to_write)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            if path == "/frames":
                body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>E2E Multi-Origin Frames</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 16px; }}
    iframe.visible-frame {{ width: 360px; height: 96px; border: 1px solid #64748b; display: block; margin: 8px 0; }}
  </style>
</head>
<body>
  <h1>Frames Workspace</h1>
  <input id="parent-input" aria-label="Parent Field" placeholder="Parent Field" value="">
  <div id="parent-status" role="status">PARENT_IDLE</div>
  <iframe id="same-frame" name="same-frame" title="Same Origin Frame" class="visible-frame" src="/frames/input?label=same"></iframe>
  <iframe id="cross-frame" name="cross-frame" title="Cross Origin Frame" class="visible-frame" src="{secondary_url}/frames/input?label=cross"></iframe>
  <iframe id="masked-frame" name="masked-frame" title="Masked Secret Frame" class="visible-frame" src="{secondary_url}/frames/masked"></iframe>
  <iframe id="srcdoc-frame" name="srcdoc-frame" title="Srcdoc Frame" class="visible-frame" srcdoc="<!doctype html><html><body><h3>Srcdoc Child</h3><input id='srcdoc-input' aria-label='Srcdoc Input' value=''><button id='srcdoc-btn' type='button' onclick=&quot;document.getElementById('srcdoc-out').textContent='SRCDOC_CLICKED'&quot;>Srcdoc Action</button><div id='srcdoc-out' role='status'>SRCDOC_IDLE</div></body></html>"></iframe>
  <iframe id="decoy-hidden" title="Hidden Decoy" src="{secondary_url}/frames/input?label=hidden" style="display:none;width:200px;height:100px"></iframe>
  <iframe id="decoy-offscreen" title="Offscreen Decoy" src="{secondary_url}/frames/input?label=offscreen" style="position:fixed;left:-5000px;top:-5000px;width:200px;height:100px"></iframe>
  <script>
    window.addEventListener("message", (ev) => {{
      if (ev && ev.data && ev.data.type === "fmu-frame-submit") {{
        document.getElementById("parent-status").textContent =
          "CHILD_SUBMITTED:" + ev.data.label + ":" + ev.data.value;
      }}
    }});
  </script>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/frames/input":
                raw_label = (qs.get("label") or ["child"])[0]
                safe_label = html_mod.escape(raw_label, quote=True)
                js_label = json.dumps(raw_label)
                body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Child Input {safe_label}</title>
  <style>
    html, body {{ margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; font-family: system-ui, sans-serif; }}
    #child-form {{ width: 100%; height: 100%; display: flex; flex-direction: column; justify-content: center; padding: 8px; box-sizing: border-box; }}
    #child-input {{ width: 100%; height: 42px; font-size: 14px; padding: 4px 8px; box-sizing: border-box; }}
    #child-status {{ font-size: 12px; color: #334155; margin-top: 4px; }}
  </style>
</head>
<body>
  <form id="child-form">
    <input id="child-input" aria-label="Child Frame Input ({safe_label})" placeholder="Child input {safe_label}" value="">
    <div id="child-status" role="status">CHILD_IDLE:{safe_label}</div>
  </form>
  <script>
    document.getElementById("child-form").addEventListener("submit", (event) => {{
      event.preventDefault();
      const v = document.getElementById("child-input").value;
      document.getElementById("child-status").textContent = "CHILD_SUBMITTED:" + v;
      window.parent.postMessage({{ type: "fmu-frame-submit", label: {js_label}, value: v }}, "*");
    }});
  </script>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/frames/masked":
                body = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Masked Secret Input</title>
  <style>
    html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; font-family: system-ui, sans-serif; }
    body { display: flex; align-items: center; padding: 8px; box-sizing: border-box; }
    #masked-input { width: 100%; height: 42px; font-size: 14px; padding: 4px 8px; box-sizing: border-box; }
  </style>
</head>
<body>
  <input id="masked-input" aria-label="Masked Secret Input" placeholder="Masked Secret" value="">
  <script>
    const inp = document.getElementById("masked-input");
    inp.addEventListener("input", () => {
      const len = inp.value.length;
      if (len > 0) inp.value = "\\u2022".repeat(len);
    });
  </script>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/frames/nested":
                body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Nested Frames Root</title></head>
<body>
  <h1>Nested Frames Root</h1>
  <iframe id="level1-frame" title="Level 1 Frame" style="width:420px;height:240px;border:1px solid #334155;" src="/frames/level2"></iframe>
  <iframe id="nested-cross" title="Nested Cross Frame" style="width:420px;height:160px;border:1px solid #334155;" src="{secondary_url}/frames/child?label=nested-cross"></iframe>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/frames/level2":
                body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Level 2 Frame</title></head>
<body>
  <h2>Level 2 Container</h2>
  <iframe id="level2-cross" title="Level 2 Cross Child" style="width:380px;height:160px;" src="{secondary_url}/frames/child?label=level2-cross"></iframe>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/frames/child":
                raw_label = (qs.get("label") or ["child"])[0]
                safe_label = html_mod.escape(raw_label, quote=True)
                body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Child Frame {safe_label}</title></head>
<body>
  <h2 id="child-title">Child Frame ({safe_label})</h2>
  <input id="child-input" aria-label="Child Frame Input ({safe_label})" placeholder="Child input {safe_label}" value="">
  <input id="child-masked" type="password" aria-label="Child Secret ({safe_label})" placeholder="Secret {safe_label}" value="">
  <button id="child-btn" type="button" onclick="document.getElementById('child-status').textContent='CHILD_SUBMITTED:' + document.getElementById('child-input').value">Child Submit ({safe_label})</button>
  <div id="child-status" role="status">CHILD_IDLE:{safe_label}</div>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/redirect/chain":
                self._send_bytes(302, b"", "text/plain; charset=utf-8", {"Location": "/redirect/meta"})
                return

            if path == "/redirect/meta":
                self._send_html(
                    '<!doctype html><html><head><meta http-equiv="refresh" content="0; url=/redirect/js"><title>Meta Redirect</title></head><body>Redirecting...</body></html>'
                )
                return

            if path == "/redirect/js":
                self._send_html(
                    "<!doctype html><html><head><title>JS Redirect</title></head><body><script>location.replace('/redirect/spa');</script></body></html>"
                )
                return

            if path == "/redirect/spa":
                body = """<!doctype html>
<html><head><title>SPA Redirect</title></head>
<body>
  <div id="redir-status" role="status">PENDING</div>
  <script>
    history.replaceState({ step: "done" }, "", "/redirect/done?ok=1#fin");
    document.title = "Redirect Done";
    document.getElementById("redir-status").textContent = "REDIRECT_CHAIN_OK";
  </script>
</body></html>"""
                self._send_html(body)
                return

            if path == "/redirect/done":
                self._send_html(
                    '<!doctype html><html><head><title>Redirect Done</title></head><body><div id="redir-status" role="status">REDIRECT_CHAIN_OK</div></body></html>'
                )
                return

            if path == "/csp/none":
                self._send_html(
                    '<!doctype html><html><head><meta charset="utf-8"><title>CSP None</title></head><body><h1>CSP None</h1><div id="csp-none-val" data-token="CSP_NONE_42">CSP_NONE_READY</div><button id="csp-none-btn" type="button">Static Button</button></body></html>',
                    extra_headers={"Content-Security-Policy": "default-src 'none'; script-src 'none'"},
                )
                return

            if path == "/csp/trusted-types":
                self._send_html(
                    '<!doctype html><html><head><meta charset="utf-8"><title>Trusted Types App</title></head><body><h1>Trusted Types</h1><div id="tt-status" data-tt="TT_ACTIVE">TRUSTED_TYPES_READY</div><button id="tt-btn" type="button">TT Button</button></body></html>',
                    extra_headers={"Content-Security-Policy": "require-trusted-types-for 'script'"},
                )
                return

            if path == "/async":
                try:
                    delay_ms = max(10, min(5000, int((qs.get("delay_ms") or ["350"])[0])))
                except ValueError:
                    delay_ms = 350
                body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Async Hydration Fixture</title></head>
<body>
  <h1>Async Workspace</h1>
  <div id="async-spinner" role="status">Loading async data...</div>
  <div id="async-slot"></div>
  <script>
    setTimeout(() => {{
      const sp = document.getElementById("async-spinner");
      if (sp) sp.remove();
      const slot = document.getElementById("async-slot");
      slot.innerHTML = '<div id="async-badge" role="status">ASYNC_READY</div><button id="async-btn" type="button" onclick="document.getElementById(\\'async-badge\\').textContent=\\'ASYNC_CLICKED\\'">Async Ready Action</button>';
    }}, {delay_ms});
  </script>
</body>
</html>"""
                self._send_html(body)
                return

            if path == "/bot-challenge":
                body = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Just a moment...</title></head>
<body>
  <div id="challenge-running">Checking your browser before accessing the site...</div>
  <div id="challenge-stage" class="cf-turnstile">Verify you are human</div>
</body>
</html>"""
                self._send_html(body)
                return

            super().do_GET()

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/forms/submit":
                length = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                ct = self.headers.get("Content-Type", "")
                fields, files = _parse_multipart_or_form(ct, raw_body)
                summary = {"ok": True, "fields": fields, "files": files}
                summary_json = json.dumps(summary, sort_keys=True)
                accept = (self.headers.get("Accept") or "").lower()
                if "application/json" in accept or "application/json" in ct.lower():
                    self._send_bytes(200, summary_json.encode("utf-8"), "application/json; charset=utf-8")
                else:
                    escaped = html_mod.escape(summary_json)
                    html_doc = (
                        "<!doctype html><html><head><meta charset='utf-8'><title>Form Submitted</title></head>"
                        f"<body><h1>Form Submitted</h1><pre id='form-result' data-testid='form-result'>{escaped}</pre>"
                        "<a href='/forms'>Back to Form</a></body></html>"
                    )
                    self._send_html(html_doc)
                return

            if path in ("/download/post", "/download/post-file"):
                length = int(self.headers.get("Content-Length") or "0")
                if length > 0:
                    _ = self.rfile.read(length)
                self._send_bytes(
                    200,
                    b"FMU_POST_DOWNLOAD_OK\n",
                    "text/plain; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="post-export.txt"'},
                )
                return

            super().do_POST()

    return _E2EHandler


class E2EFixtureServer:
    """Dual-origin local HTTP fixture server wrapping BenchWebServer + E2E opaque-box routes."""

    def __init__(self) -> None:
        handler_cls = _make_e2e_handler()
        self.primary_server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.secondary_server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.primary_port = int(self.primary_server.server_address[1])
        self.secondary_port = int(self.secondary_server.server_address[1])
        self.primary_url = f"http://127.0.0.1:{self.primary_port}"
        self.secondary_url = f"http://127.0.0.1:{self.secondary_port}"

        for srv in (self.primary_server, self.secondary_server):
            setattr(srv, "_e2e_primary_url", self.primary_url)
            setattr(srv, "_e2e_secondary_url", self.secondary_url)

        self._threads: list[threading.Thread] = []

    @property
    def base_url(self) -> str:
        return self.primary_url

    def url(self, path: str) -> str:
        p = path if path.startswith("/") else f"/{path}"
        return f"{self.primary_url}{p}"

    def secondary(self, path: str) -> str:
        p = path if path.startswith("/") else f"/{path}"
        return f"{self.secondary_url}{p}"

    def start(self) -> E2EFixtureServer:
        if not self._threads:
            for name, srv in (("primary", self.primary_server), ("secondary", self.secondary_server)):
                t = threading.Thread(target=srv.serve_forever, name=f"fmu-e2e-http-{name}", daemon=True)
                t.start()
                self._threads.append(t)
        return self

    def stop(self) -> None:
        for srv in (self.primary_server, self.secondary_server):
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        self._threads.clear()

    def __enter__(self) -> E2EFixtureServer:
        return self.start()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()


def find_playwright_chromium_executable(pw: Any) -> str | None:
    """Return a fallback full Chromium executable path when Playwright's pinned build is absent."""
    try:
        pinned = Path(str(pw.chromium.executable_path))
        if pinned.is_file():
            return None
    except Exception:
        pass

    pw_env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    roots: list[Path] = []
    if pw_env and pw_env != "0":
        roots.append(Path(pw_env).expanduser())
    if sys.platform == "darwin":
        roots.append(Path.home() / "Library" / "Caches" / "ms-playwright")
        patterns = ("chromium-*/chrome-mac-*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",)
    elif sys.platform == "win32":
        lad = os.environ.get("LOCALAPPDATA", "").strip()
        if lad:
            roots.append(Path(lad) / "ms-playwright")
        roots.append(Path.home() / "AppData" / "Local" / "ms-playwright")
        patterns = ("chromium-*/chrome-win64/chrome.exe", "chromium-*/chrome-win32/chrome.exe")
    else:
        roots.append(Path.home() / ".cache" / "ms-playwright")
        patterns = ("chromium-*/chrome-linux*/chrome",)

    for root in roots:
        if not root.is_dir():
            continue
        for pat in patterns:
            matches = sorted(root.glob(pat))
            if matches and matches[-1].is_file():
                return str(matches[-1])
    return None


class RealExtensionBrowser:
    """Real Playwright full-Chromium browser loading a bridge-port-patched copy of extension/."""

    def __init__(
        self,
        bridge_port: int | None = None,
        *,
        runtime: Any = None,
        user_url: str = "about:blank",
        window_size: tuple[int, int] | None = (720, 520),
        window_pos: tuple[int, int] | None = (50, 50),
        service_worker_timeout: float = 15.0,
        bridge_timeout: float = 15.0,
    ) -> None:
        if bridge_port is None:
            env_port = os.environ.get("FMU_BRIDGE_PORT", "").strip()
            bridge_port = int(env_port) if env_port else 19222
        self.bridge_port = int(bridge_port)
        self.runtime = runtime
        self.user_url = user_url
        self.window_size = window_size
        self.window_pos = window_pos
        self.service_worker_timeout = service_worker_timeout
        self.bridge_timeout = bridge_timeout

        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._pw: Any = None
        self.context: Any = None
        self.user_page: Any = None
        self.service_worker: Any = None
        self.ext_dir: Path = Path()
        self.profile_dir: Path = Path()

    def __enter__(self) -> RealExtensionBrowser:
        from playwright.sync_api import sync_playwright

        src_ext = ROOT / "extension"
        if not (src_ext / "manifest.json").is_file() or not (src_ext / "background.js").is_file():
            raise FileNotFoundError(f"MV3 extension files missing under {src_ext}")

        self._tmpdir = tempfile.TemporaryDirectory(prefix="fmu-e2e-ext-")
        tmp_root = Path(self._tmpdir.name)
        self.ext_dir = tmp_root / "ext"
        self.profile_dir = tmp_root / "profile"
        shutil.copytree(src_ext, self.ext_dir)
        self.profile_dir.mkdir(parents=True, exist_ok=True)

        target_ws = f"ws://127.0.0.1:{self.bridge_port}/ext"
        patched_ext_files = 0
        for candidate in [self.ext_dir / "background.js", *sorted((self.ext_dir / "lib").glob("*.js"))]:
            if not candidate.is_file():
                continue
            src_text = candidate.read_text(encoding="utf-8")
            if "ws://127.0.0.1:19222/ext" in src_text:
                candidate.write_text(src_text.replace("ws://127.0.0.1:19222/ext", target_ws), encoding="utf-8")
                patched_ext_files += 1
        if patched_ext_files == 0:
            raise RuntimeError("Expected ws://127.0.0.1:19222/ext in extension/background.js or extension/lib/*.js")

        args = [
            f"--disable-extensions-except={self.ext_dir}",
            f"--load-extension={self.ext_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ]
        if self.window_size is not None:
            args.append(f"--window-size={int(self.window_size[0])},{int(self.window_size[1])}")
        if self.window_pos is not None:
            args.append(f"--window-position={int(self.window_pos[0])},{int(self.window_pos[1])}")

        headless = False
        if browser_fixture_headless():
            args.append("--headless=new")

        bridge = None
        if self.runtime is not None:
            bridge = self.runtime.browser.ensure_bridge()

        self._pw = sync_playwright().start()
        try:
            launch_kwargs: dict[str, Any] = {
                "headless": headless,
                "args": args,
            }
            fallback_exe = find_playwright_chromium_executable(self._pw)
            if fallback_exe:
                launch_kwargs["executable_path"] = fallback_exe
            else:
                launch_kwargs["channel"] = "chromium"
            self.context = self._pw.chromium.launch_persistent_context(
                str(self.profile_dir),
                **launch_kwargs,
            )
            if self.context.pages:
                self.user_page = self.context.pages[0]
            else:
                self.user_page = self.context.new_page()
            # Restore Chrome's native chrome.downloads flow so MV3 onDeterminingFilename captures downloads
            try:
                dl_cdp = self.context.new_cdp_session(self.user_page)
                try:
                    dl_cdp.send("Browser.setDownloadBehavior", {"behavior": "default"})
                finally:
                    dl_cdp.detach()
            except Exception:
                pass
            if self.user_url and self.user_url != "about:blank":
                self.user_page.goto(self.user_url, wait_until="domcontentloaded")

            if self.context.service_workers:
                self.service_worker = self.context.service_workers[0]
            else:
                self.service_worker = self.context.wait_for_event(
                    "serviceworker",
                    timeout=int(self.service_worker_timeout * 1000),
                )

            if bridge is not None:
                if not bridge.wait_connected(timeout=self.bridge_timeout):
                    raise TimeoutError(
                        f"MV3 extension service worker did not connect to ws://127.0.0.1:{self.bridge_port}/ext "
                        f"within {self.bridge_timeout}s"
                    )
        except Exception:
            self.close()
            raise

        return self

    def close(self) -> None:
        if self.context is not None:
            try:
                self.context.close()
            except Exception:
                pass
            self.context = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None
        if self._tmpdir is not None:
            try:
                self._tmpdir.cleanup()
            except OSError:
                shutil.rmtree(self._tmpdir.name, ignore_errors=True)
            self._tmpdir = None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


def find_real_browser_executable(preferred: str = "auto") -> str:
    """Locate a real system Edge or Chrome executable; raise FileNotFoundError if absent."""
    pref = preferred.lower().strip()
    candidates: list[str] = []

    try:
        from fmu.platform import get_platform_backend

        backend = get_platform_backend()
        bp = getattr(backend, "browser_paths", None)
        if bp is not None:
            order = ("edge", "chrome") if pref == "edge" else ("chrome", "edge")
            for bname in order:
                found = bp.find_browser_executable(bname)
                if found:
                    candidates.append(found)
    except Exception:
        pass

    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        edge_paths = [
            Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(local) / "Microsoft" / "Edge" / "Application" / "msedge.exe" if local else Path(),
        ]
        chrome_paths = [
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe" if local else Path(),
        ]
        ordered = edge_paths + chrome_paths if pref in ("auto", "edge", "msedge") else chrome_paths + edge_paths
        for p in ordered:
            if str(p) and p.is_file():
                candidates.append(str(p))
        for cmd in (("msedge", "chrome") if pref != "chrome" else ("chrome", "msedge")):
            w = shutil.which(cmd)
            if w:
                candidates.append(w)
    elif sys.platform == "darwin":
        mac_edge = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
        mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        mac_chromium = "/Applications/Chromium.app/Contents/MacOS/Chromium"
        ordered = (
            [mac_edge, mac_chrome, mac_chromium]
            if pref in ("edge", "msedge")
            else [mac_chrome, mac_edge, mac_chromium]
        )
        for p in ordered:
            if Path(p).is_file():
                candidates.append(p)
    else:
        cmds = (
            ("microsoft-edge", "google-chrome", "chromium", "chromium-browser")
            if pref in ("edge", "msedge")
            else ("google-chrome", "microsoft-edge", "chromium", "chromium-browser")
        )
        for cmd in cmds:
            w = shutil.which(cmd)
            if w:
                candidates.append(w)

    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand
    raise FileNotFoundError(
        f"No real system browser executable found (preferred={preferred!r}) on {sys.platform}"
    )


class RealCdpBrowser:
    """Launches real system Edge/Chrome with --remote-debugging-port and ephemeral --user-data-dir."""

    def __init__(
        self,
        *,
        browser: str = "auto",
        executable_path: str | None = None,
        window_size: tuple[int, int] | None = (720, 520),
        window_pos: tuple[int, int] | None = (50, 50),
        startup_timeout: float = 15.0,
        set_env: bool = True,
    ) -> None:
        self.browser = browser
        self.executable_path = executable_path
        self.window_size = window_size
        self.window_pos = window_pos
        self.startup_timeout = startup_timeout
        self.set_env = set_env

        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self.profile_dir: Path = Path()
        self.cdp_port: int = 0
        self.ws_url: str = ""
        self.proc: subprocess.Popen[str] | None = None
        self._saved_env: dict[str, str | None] = {}

    def __enter__(self) -> RealCdpBrowser:
        exe = self.executable_path or find_real_browser_executable(self.browser)
        self.executable_path = exe
        self.cdp_port = allocate_free_port()
        self._tmpdir = tempfile.TemporaryDirectory(prefix="fmu-e2e-cdp-")
        self.profile_dir = Path(self._tmpdir.name) / "cdp-profile"
        self.profile_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            exe,
            f"--remote-debugging-port={self.cdp_port}",
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ]
        if self.window_size is not None:
            cmd.append(f"--window-size={int(self.window_size[0])},{int(self.window_size[1])}")
        if self.window_pos is not None:
            cmd.append(f"--window-position={int(self.window_pos[0])},{int(self.window_pos[1])}")
        if browser_fixture_headless():
            cmd.append("--headless=new")
        cmd.append("about:blank")

        self.proc = subprocess.Popen(
            cmd,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        deadline = time.perf_counter() + self.startup_timeout
        version_url = f"http://127.0.0.1:{self.cdp_port}/json/version"
        last_err: Exception | None = None
        while time.perf_counter() < deadline:
            if self.proc.poll() is not None:
                stderr_txt = self.proc.stderr.read() if self.proc.stderr else ""
                raise RuntimeError(
                    f"RealCdpBrowser ({exe}) exited prematurely with code {self.proc.returncode}: {stderr_txt.strip()}"
                )
            try:
                with urllib.request.urlopen(version_url, timeout=1.0) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
                ws = str(info.get("webSocketDebuggerUrl") or "").strip()
                if ws:
                    self.ws_url = ws
                    break
            except Exception as exc:
                last_err = exc
                time.sleep(0.1)

        if not self.ws_url:
            self.close()
            raise TimeoutError(
                f"RealCdpBrowser ({exe}) did not expose webSocketDebuggerUrl on port {self.cdp_port}: {last_err}"
            )

        if self.set_env:
            self._saved_env = {
                "FMU_CDP_URL": os.environ.get("FMU_CDP_URL"),
                "FMU_USE_EXTENSION": os.environ.get("FMU_USE_EXTENSION"),
            }
            os.environ["FMU_CDP_URL"] = self.ws_url
            os.environ["FMU_USE_EXTENSION"] = "0"

        return self

    def close(self) -> None:
        for k, prev in self._saved_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev
        self._saved_env.clear()

        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    try:
                        self.proc.kill()
                        self.proc.wait(timeout=2.0)
                    except Exception:
                        pass
                except Exception:
                    pass
            if self.proc.stderr is not None:
                try:
                    self.proc.stderr.close()
                except Exception:
                    pass
            self.proc = None

        if self._tmpdir is not None:
            try:
                self._tmpdir.cleanup()
            except OSError:
                shutil.rmtree(self._tmpdir.name, ignore_errors=True)
            self._tmpdir = None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class Win32Inspect:
    """Direct ctypes user32/kernel32 window & cursor inspection helpers (Windows)."""

    _user32_cache: Any = None

    @classmethod
    def available(cls) -> bool:
        return sys.platform == "win32"

    @classmethod
    def _user32(cls) -> Any:
        if sys.platform != "win32":
            raise RuntimeError("Win32Inspect requires Windows (sys.platform == 'win32')")
        if cls._user32_cache is None:
            u32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
            hwnd_t = ctypes.c_void_p
            u32.GetForegroundWindow.argtypes = []
            u32.GetForegroundWindow.restype = hwnd_t
            u32.SetForegroundWindow.argtypes = [hwnd_t]
            u32.SetForegroundWindow.restype = ctypes.c_bool
            u32.BringWindowToTop.argtypes = [hwnd_t]
            u32.BringWindowToTop.restype = ctypes.c_bool
            u32.IsIconic.argtypes = [hwnd_t]
            u32.IsIconic.restype = ctypes.c_bool
            u32.IsWindow.argtypes = [hwnd_t]
            u32.IsWindow.restype = ctypes.c_bool
            u32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
            u32.GetCursorPos.restype = ctypes.c_bool
            u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
            u32.SetCursorPos.restype = ctypes.c_bool
            u32.GetWindowRect.argtypes = [hwnd_t, ctypes.POINTER(_RECT)]
            u32.GetWindowRect.restype = ctypes.c_bool
            u32.GetWindowTextW.argtypes = [hwnd_t, ctypes.c_wchar_p, ctypes.c_int]
            u32.GetWindowTextW.restype = ctypes.c_int
            u32.GetWindowThreadProcessId.argtypes = [hwnd_t, ctypes.POINTER(ctypes.c_uint32)]
            u32.GetWindowThreadProcessId.restype = ctypes.c_uint32
            cls._user32_cache = u32
        return cls._user32_cache

    @classmethod
    def get_foreground_window(cls) -> int:
        return int(cls._user32().GetForegroundWindow() or 0)

    @classmethod
    def set_foreground_window(cls, hwnd: int) -> bool:
        u32 = cls._user32()
        h = ctypes.c_void_p(int(hwnd))
        # Test setup only: a desktop-hosted runner may not own the foreground
        # input queue. Attach briefly to establish the controlled distraction
        # window before starting the guard; never use this in the FMU backend.
        u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        u32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        u32.AttachThreadInput.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_bool]
        u32.AttachThreadInput.restype = ctypes.c_bool
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentThreadId.restype = ctypes.c_uint32
        current = kernel32.GetCurrentThreadId()
        foreground = u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), None)
        attached = foreground != current and bool(u32.AttachThreadInput(current, foreground, True))
        try:
            u32.BringWindowToTop(h)
            return bool(u32.SetForegroundWindow(h))
        finally:
            if attached:
                u32.AttachThreadInput(current, foreground, False)

    @classmethod
    def wait_foreground_window(cls, hwnd: int, timeout: float = 5.0) -> bool:
        deadline = time.perf_counter() + timeout
        target = int(hwnd)
        while time.perf_counter() < deadline:
            if cls.get_foreground_window() == target:
                return True
            cls.set_foreground_window(target)
            time.sleep(0.05)
        return cls.get_foreground_window() == target

    @classmethod
    def get_cursor_pos(cls) -> tuple[int, int]:
        pt = _POINT()
        if not cls._user32().GetCursorPos(ctypes.byref(pt)):
            raise OSError(ctypes.get_last_error(), "GetCursorPos failed")
        return (int(pt.x), int(pt.y))

    @classmethod
    def set_cursor_pos(cls, x: int, y: int) -> bool:
        return bool(cls._user32().SetCursorPos(int(x), int(y)))

    @classmethod
    def get_window_rect(cls, hwnd: int) -> tuple[int, int, int, int]:
        rect = _RECT()
        if not cls._user32().GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(rect)):
            raise OSError(ctypes.get_last_error(), f"GetWindowRect({hwnd}) failed")
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))

    @classmethod
    def get_window_text(cls, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        n = cls._user32().GetWindowTextW(ctypes.c_void_p(int(hwnd)), buf, len(buf))
        return buf.value[:n] if n > 0 else ""

    @classmethod
    def is_iconic(cls, hwnd: int) -> bool:
        return bool(cls._user32().IsIconic(ctypes.c_void_p(int(hwnd))))

    @classmethod
    def is_window(cls, hwnd: int) -> bool:
        return bool(cls._user32().IsWindow(ctypes.c_void_p(int(hwnd))))

    @classmethod
    def get_window_pid(cls, hwnd: int) -> int:
        pid = ctypes.c_uint32(0)
        cls._user32().GetWindowThreadProcessId(ctypes.c_void_p(int(hwnd)), ctypes.byref(pid))
        return int(pid.value)


_READY_RE = re.compile(r"READY\s+hwnd=(\d+)\s+pid=(\d+)(?:\s+state_port=(\d+))?")
_DISTRACTION_STATE_RE = re.compile(
    r"DISTRACTION_STATE\s+text=(.*?)\s+focused=(true|false)\s+key_events=(\d+)\s*$"
)


class WinGuiPair:
    """Launches win_gui_target.py + win_gui_distraction.py, locks foreground, and anchors cursor."""

    def __init__(
        self,
        *,
        target_args: list[str] | None = None,
        distraction_args: list[str] | None = None,
        foreground_timeout: float = 5.0,
        startup_timeout: float = 15.0,
        verify_foreground: bool = True,
        anchor_cursor: bool = True,
        anchor_offset: tuple[int, int] | None = None,
    ) -> None:
        self.target_args = list(target_args or [])
        self.distraction_args = list(distraction_args or [])
        self.foreground_timeout = foreground_timeout
        self.startup_timeout = startup_timeout
        self.verify_foreground = verify_foreground
        self.anchor_cursor = anchor_cursor
        self.anchor_offset = anchor_offset

        self.target_proc: subprocess.Popen[str] | None = None
        self.distraction_proc: subprocess.Popen[str] | None = None
        self.target_hwnd: int = 0
        self.target_pid: int = 0
        self.target_state_port: int | None = None
        self.distraction_hwnd: int = 0
        self.distraction_pid: int = 0
        self.distraction_state_port: int | None = None
        self.anchor_pos: tuple[int, int] | None = None
        self.final_distraction_state: dict[str, Any] | None = None
        self.final_target_state: dict[str, Any] | None = None
        self._remaining_stdout: dict[str, list[str]] = {"target": [], "distraction": []}

    @staticmethod
    def _spawn_gui(script_name: str, extra_args: list[str]) -> subprocess.Popen[str]:
        script_path = FIXTURES_DIR / script_name
        if not script_path.is_file():
            raise FileNotFoundError(f"GUI fixture script not found: {script_path}")
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [sys.executable, str(script_path), "--state-port", "0", *extra_args]
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )

    @staticmethod
    def _wait_ready(proc: subprocess.Popen[str], name: str, timeout: float) -> tuple[int, int, int | None]:
        q: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                q.put(line)
            q.put(None)

        # Read lines incrementally with a single helper thread only until READY arrives
        line_box: list[str | None] = []

        def _read_until_ready() -> None:
            assert proc.stdout is not None
            while True:
                line = proc.stdout.readline()
                if not line:
                    q.put(None)
                    return
                q.put(line)
                if "READY " in line:
                    return

        t = threading.Thread(target=_read_until_ready, daemon=True)
        t.start()
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            rem = max(0.05, deadline - time.perf_counter())
            try:
                item = q.get(timeout=min(0.25, rem))
            except queue.Empty:
                if proc.poll() is not None:
                    err_txt = proc.stderr.read() if proc.stderr else ""
                    raise RuntimeError(
                        f"{name} exited with code {proc.returncode} before READY: {err_txt.strip()}"
                    )
                continue
            if item is None:
                err_txt = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"{name} closed stdout before READY (code={proc.poll()}): {err_txt.strip()}")
            line_box.append(item)
            m = _READY_RE.search(item)
            if m:
                hwnd = int(m.group(1))
                pid = int(m.group(2))
                state_port = int(m.group(3)) if m.group(3) else None
                return hwnd, pid, state_port
        raise TimeoutError(f"{name} did not emit READY within {timeout}s (output={line_box!r})")

    @staticmethod
    def _query_ipc(port: int | None, proc: subprocess.Popen[str] | None, cmd: str) -> dict[str, Any]:
        payload = json.dumps({"cmd": cmd}) + "\n"
        if port is not None:
            with socket.create_connection(("127.0.0.1", port), timeout=3.0) as conn:
                conn.sendall(payload.encode("utf-8"))
                chunks: list[bytes] = []
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    if b"\n" in chunk:
                        break
                raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw)
                if "error" in parsed:
                    raise RuntimeError(f"Fixture command {cmd!r} failed: {parsed['error']}")
                return dict(parsed.get("result") or {})
        if proc is not None and proc.stdin is not None and proc.stdout is not None:
            proc.stdin.write(payload)
            proc.stdin.flush()
            deadline = time.perf_counter() + 3.0
            while time.perf_counter() < deadline:
                line = proc.stdout.readline()
                if line.startswith("CMD_RESP "):
                    parsed = json.loads(line[len("CMD_RESP "):])
                    return dict(parsed.get("result") or {})
        raise RuntimeError(f"Unable to query fixture command {cmd!r}")

    def get_target_state(self) -> dict[str, Any]:
        return self._query_ipc(self.target_state_port, self.target_proc, "get_state")

    def get_distraction_state(self) -> dict[str, Any]:
        return self._query_ipc(self.distraction_state_port, self.distraction_proc, "get_state")

    def __enter__(self) -> WinGuiPair:
        if os.environ.get("FMU_INTERACTIVE_TEST_DESKTOP") != "1":
            raise RuntimeError("WinGuiPair requires an isolated test desktop (FMU_INTERACTIVE_TEST_DESKTOP=1)")
        try:
            self.target_proc = self._spawn_gui("win_gui_target.py", self.target_args)
            self.target_hwnd, self.target_pid, self.target_state_port = self._wait_ready(
                self.target_proc, "win_gui_target.py", self.startup_timeout
            )

            self.distraction_proc = self._spawn_gui("win_gui_distraction.py", self.distraction_args)
            self.distraction_hwnd, self.distraction_pid, self.distraction_state_port = self._wait_ready(
                self.distraction_proc, "win_gui_distraction.py", self.startup_timeout
            )

            if sys.platform == "win32" and self.verify_foreground:
                if not Win32Inspect.wait_foreground_window(
                    self.distraction_hwnd, timeout=self.foreground_timeout
                ):
                    fg = Win32Inspect.get_foreground_window()
                    raise RuntimeError(
                        f"Failed to verify GetForegroundWindow() == distraction_hwnd ({self.distraction_hwnd}); "
                        f"actual foreground hwnd={fg} ({Win32Inspect.get_window_text(fg)!r})"
                    )
                if self.anchor_cursor:
                    left, top, right, bottom = Win32Inspect.get_window_rect(self.distraction_hwnd)
                    if self.anchor_offset is not None:
                        ax = left + int(self.anchor_offset[0])
                        ay = top + int(self.anchor_offset[1])
                    else:
                        ax = left + max(60, (right - left) // 2)
                        ay = top + max(80, min(140, (bottom - top) // 3))
                    if not Win32Inspect.set_cursor_pos(ax, ay):
                        raise RuntimeError(f"SetCursorPos({ax}, {ay}) failed")
                    self.anchor_pos = Win32Inspect.get_cursor_pos()
        except Exception:
            self.close()
            raise

        return self

    @staticmethod
    def _shutdown_gui(
        proc: subprocess.Popen[str] | None,
        port: int | None,
        name: str,
    ) -> str:
        if proc is None:
            return ""
        if proc.poll() is None and port is not None:
            try:
                WinGuiPair._query_ipc(port, proc, "quit")
            except Exception:
                pass
        try:
            out, _ = proc.communicate(timeout=3.0)
            return out or ""
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                out, _ = proc.communicate(timeout=2.0)
                return out or ""
            except subprocess.TimeoutExpired:
                proc.kill()
                out, _ = proc.communicate(timeout=2.0)
                return out or ""
        except Exception:
            return ""

    def close(self) -> None:
        if self.distraction_proc is not None:
            try:
                if self.distraction_proc.poll() is None:
                    self.final_distraction_state = self.get_distraction_state()
            except Exception:
                pass
            dist_out = self._shutdown_gui(
                self.distraction_proc, self.distraction_state_port, "win_gui_distraction.py"
            )
            for line in dist_out.splitlines():
                m = _DISTRACTION_STATE_RE.search(line)
                if m:
                    self.final_distraction_state = {
                        "text": m.group(1),
                        "focused": m.group(2) == "true",
                        "key_events": int(m.group(3)),
                    }
            self.distraction_proc = None

        if self.target_proc is not None:
            try:
                if self.target_proc.poll() is None:
                    self.final_target_state = self.get_target_state()
            except Exception:
                pass
            tgt_out = self._shutdown_gui(
                self.target_proc, self.target_state_port, "win_gui_target.py"
            )
            for line in tgt_out.splitlines():
                if line.startswith("TARGET_STATE "):
                    try:
                        self.final_target_state = json.loads(line[len("TARGET_STATE "):])
                    except ValueError:
                        pass
            self.target_proc = None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


def run_cli(
    *args: str,
    input_text: str | None = None,
    env: E2EEnv | dict[str, str] | None = None,
    timeout: float = 45.0,
) -> subprocess.CompletedProcess[str]:
    """Execute bin/fmu in a subprocess with captured UTF-8 stdout/stderr."""
    if isinstance(env, E2EEnv):
        proc_env = env.env
    elif env is not None:
        proc_env = dict(env)
    else:
        proc_env = dict(os.environ)

    return subprocess.run(
        [sys.executable, str(BIN_FMU), *args],
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=proc_env,
        cwd=str(ROOT),
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


class McpStdioClient:
    """Line-delimited JSON-RPC 2.0 client over an `fmu mcp` subprocess."""

    def __init__(
        self,
        *,
        env: E2EEnv | dict[str, str] | None = None,
        extra_args: list[str] | None = None,
    ) -> None:
        if isinstance(env, E2EEnv):
            self._env = env.env
        elif env is not None:
            self._env = dict(env)
        else:
            self._env = dict(os.environ)
        self._extra_args = list(extra_args or [])
        self._proc: subprocess.Popen[str] | None = None
        self._out_queue: queue.Queue[str | None] = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._next_id = 1

    def __enter__(self) -> McpStdioClient:
        self._proc = subprocess.Popen(
            [sys.executable, str(BIN_FMU), "mcp", *self._extra_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._env,
            cwd=str(ROOT),
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        self._reader_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader_thread.start()
        return self

    def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            for line in self._proc.stdout:
                self._out_queue.put(line)
        finally:
            self._out_queue.put(None)

    def send_raw(self, line: str) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("McpStdioClient is not running")
        payload = line if line.endswith("\n") else line + "\n"
        self._proc.stdin.write(payload)
        self._proc.stdin.flush()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send_raw(json.dumps(msg))

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send_raw(json.dumps(msg))

        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            rem = max(0.05, deadline - time.perf_counter())
            try:
                raw = self._out_queue.get(timeout=min(0.5, rem))
            except queue.Empty:
                if self._proc is not None and self._proc.poll() is not None:
                    stderr_txt = self._proc.stderr.read() if self._proc.stderr else ""
                    raise RuntimeError(
                        f"fmu mcp exited with code {self._proc.returncode} while waiting for {method}: {stderr_txt}"
                    )
                continue
            if raw is None:
                stderr_txt = self._proc.stderr.read() if (self._proc and self._proc.stderr) else ""
                raise EOFError(f"fmu mcp closed stdout before answering {method}: {stderr_txt}")
            stripped = raw.strip()
            if not stripped:
                continue
            resp = json.loads(stripped)
            if resp.get("id") == req_id:
                return resp
        raise TimeoutError(f"Timed out after {timeout}s waiting for MCP response to {method}")

    def initialize(self, *, timeout: float = 15.0) -> dict[str, Any]:
        resp = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "fmu-e2e-harness", "version": "1.0"},
            },
            timeout=timeout,
        )
        self.notify("notifications/initialized")
        return resp

    def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        name: str = "cua",
        timeout: float = 45.0,
    ) -> dict[str, Any]:
        return self.request(
            "tools/call",
            {"name": name, "arguments": arguments},
            timeout=timeout,
        )

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin is not None:
                try:
                    self._proc.stdin.close()
                except Exception:
                    pass
            try:
                self._proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
        finally:
            if self._proc.stdout is not None:
                try:
                    self._proc.stdout.close()
                except Exception:
                    pass
            if self._proc.stderr is not None:
                try:
                    self._proc.stderr.close()
                except Exception:
                    pass
            self._proc = None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()
