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
                self.assertEqual(ipc.request({'shutdown_daemon': True})['text'],'# fmu daemon stopped')
                deadline=time.monotonic()+8
                while ipc.is_daemon_running() and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertFalse(ipc.is_daemon_running())


if __name__ == "__main__":
    unittest.main(verbosity=2)
