# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Section 7 attribution terms in ATTRIBUTION.md.
"""Read-only Windows regressions; never create a visible window or inject input."""

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class WindowsDesktopSafety(unittest.TestCase):
    def test_slow_cold_daemon_start_waits_for_readiness(self):
        from e2e_harness import E2EEnv
        from fmu.cli import execute_via_daemon

        with E2EEnv() as env:
            entry = env.root / "slow_start.py"
            entry.write_text(
                "import time\ntime.sleep(1.6)\nfrom fmu.cli import main\nmain()\n",
                encoding="utf-8",
            )
            result = execute_via_daemon({"bridgeStatus": True}, entry)
            self.assertIn("# fmu-web bridge", result)
            self.assertIn("connected=false", result)

    def test_native_suite_requires_dedicated_desktop_before_launching_fixtures(self):
        env = dict(os.environ)
        env.pop("FMU_INTERACTIVE_TEST_DESKTOP", None)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tests/test_e2e_windows.py")],
            capture_output=True, text=True, encoding="utf-8", env=env,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=15,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Run only on a dedicated test desktop", result.stderr)
        self.assertIn("Ran 0 tests", result.stderr)

    def test_probe_preserves_thread_dpi_context(self):
        from fmu.platform.windows.guard import WindowsIntrusionProbe

        user32 = ctypes.WinDLL("user32")
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.AreDpiAwarenessContextsEqual.restype = ctypes.c_bool
        original = user32.GetThreadDpiAwarenessContext()
        try:
            for context in (-1, -2, -4):
                user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(context))
                before = user32.GetThreadDpiAwarenessContext()
                point = WindowsIntrusionProbe().cursor_position()
                self.assertIsNotNone(point)
                self.assertTrue(user32.AreDpiAwarenessContextsEqual(
                    before, user32.GetThreadDpiAwarenessContext()))
        finally:
            user32.SetThreadDpiAwarenessContext(original)

    def test_python_module_entrypoint(self):
        result = subprocess.run(
            [sys.executable, "-m", "fmu", "--version"],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Based on Faster Mac Use by lifan-builds", result.stdout)

    def test_shutdown_delivers_response_before_daemon_exit(self):
        import time
        from e2e_harness import E2EEnv
        from fmu.cli import execute_via_daemon
        from fmu.platform import get_platform_backend

        for _ in range(3):
            with E2EEnv():
                entry=ROOT/'src/fmu/cli.py'
                execute_via_daemon({'bridgeStatus': True},entry)
                ipc=get_platform_backend().make_runtime_ipc()
                self.assertEqual(ipc.request({'shutdown_daemon': True, 'force': True})['text'],'# fmu daemon stopped')
                deadline=time.monotonic()+8
                while ipc.is_daemon_running() and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertFalse(ipc.is_daemon_running())

    def test_failed_boot_preserves_stderr_and_next_start_recovers(self):
        from e2e_harness import E2EEnv
        from fmu.cli import execute_via_daemon

        with E2EEnv() as env:
            entry=env.root/'broken_start.py'
            entry.write_text('raise RuntimeError("FMU_BOOT_TEST_MARKER 中文启动失败")\n',encoding='utf8')
            with self.assertRaisesRegex(RuntimeError,'DAEMON_START_EXITED.*startup log=') as caught:
                execute_via_daemon({'bridgeStatus':True},entry)
            self.assertIn('FMU_BOOT_TEST_MARKER',str(caught.exception))
            logs=list(env.home.glob('daemon-boot/*.log'))
            self.assertEqual(len(logs),1)
            self.assertIn('Traceback',logs[0].read_text(encoding='utf8',errors='replace'))
            self.assertIn('FMU_BOOT_TEST_MARKER',logs[0].read_text(encoding='utf8',errors='replace'))
            self.assertIn('# fmu-web bridge',execute_via_daemon({'bridgeStatus':True},ROOT/'src/fmu/cli.py'))

    def test_concurrent_cold_start_uses_one_daemon(self):
        from concurrent.futures import ThreadPoolExecutor
        from e2e_harness import E2EEnv
        from fmu.cli import execute_via_daemon

        with E2EEnv() as env:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results=list(pool.map(lambda _:execute_via_daemon({'bridgeStatus':True},ROOT/'src/fmu/cli.py'),range(4)))
            self.assertTrue(all('# fmu-web bridge' in result for result in results),results)
            self.assertEqual(len(list(env.home.glob('daemon-boot/*.log'))),1)

    def test_discovery_publication_retries_transient_windows_sharing_error(self):
        from e2e_harness import E2EEnv
        from fmu.cli import execute_via_daemon

        with E2EEnv() as env:
            entry=env.root/'sharing_start.py'
            entry.write_text(
                'import os\nfrom fmu import cli\noriginal=os.replace\nfailed=False\n'
                'def replace(source,target):\n'
                ' global failed\n'
                ' if not failed and str(target).endswith(".port.json"):\n'
                '  failed=True\n  raise PermissionError("transient sharing violation")\n'
                ' return original(source,target)\n'
                'os.replace=replace\ncli.main()\n',encoding='utf8')
            self.assertIn('# fmu-web bridge',execute_via_daemon({'bridgeStatus':True},entry))

    def test_stale_discovery_file_never_causes_unauthorized_token_on_cold_start(self):
        import json
        import socket
        import tempfile
        import threading
        import time
        from fmu.platform.windows.ipc import LoopbackTcpIPC

        with tempfile.TemporaryDirectory() as tmp:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
                port = int(probe.getsockname()[1])
            ipc = LoopbackTcpIPC(f"127.0.0.1:{port}")
            ipc.discovery_file = Path(tmp) / f"runtime-{port}.port.json"
            ipc.discovery_file.write_text(
                json.dumps({"host": "127.0.0.1", "port": port, "pid": 99999, "token": "stale-token"}) + "\n",
                encoding="utf-8",
            )
            stop_ev = threading.Event()
            ready_entered = threading.Event()
            serve_err: list[BaseException] = []

            def _on_ready():
                ready_entered.set()
                time.sleep(0.4)

            def _serve():
                try:
                    ipc.serve(lambda _req, _pid: {"text": "ok"}, stop_ev, on_ready=_on_ready)
                except BaseException as exc:
                    serve_err.append(exc)

            t = threading.Thread(target=_serve, daemon=True)
            t.start()
            try:
                self.assertTrue(ready_entered.wait(timeout=5.0))
                deadline = time.monotonic() + 5.0
                while not ipc.is_daemon_running() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ipc.is_daemon_running())
                resp = ipc.request({"ping": True}, timeout=5.0)
                self.assertEqual(resp["text"], "ok")
            finally:
                stop_ev.set()
                try:
                    ipc.request({"shutdown_daemon": True, "force": True}, timeout=2.0)
                except Exception:
                    pass
                t.join(timeout=5.0)
            self.assertEqual(serve_err, [])

    def test_detached_popen_uses_create_no_window_not_detached_process(self):
        from fmu.platform import get_platform_backend

        kwargs = get_platform_backend().detached_popen_kwargs()
        flags = int(kwargs.get("creationflags") or 0)
        self.assertTrue(flags & subprocess.CREATE_NO_WINDOW)
        self.assertTrue(flags & subprocess.CREATE_NEW_PROCESS_GROUP)
        self.assertFalse(flags & subprocess.DETACHED_PROCESS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
