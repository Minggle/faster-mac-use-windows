#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Real macOS (darwin) 4-tier opaque-box E2E test suite (zero mocks, zero skips).

Imports cleanly on any Python 3.10+ platform (all macOS-specific CoreGraphics,
lsappinfo, open, osascript, and AX calls live inside test helpers/methods).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import time
from typing import Any
import unittest
import zlib

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
TESTS_DIR = ROOT / "tests"
BENCHMARKS_DIR = ROOT / "benchmarks"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARKS_DIR))

from e2e_harness import (  # noqa: E402
    E2EEnv,
    E2EFixtureServer,
    RealCdpBrowser,
    run_cli,
    runtime_session,
    tier_marker,
)


def _guard_cls() -> type[Any]:
    from guard import BackgroundIntrusionGuard

    return BackgroundIntrusionGuard


def _parse_png_info(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError(f"Invalid PNG signature in {path} (len={len(data)})")
    if data[12:16] != b"IHDR":
        raise AssertionError(f"Missing PNG IHDR chunk in {path}")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _write_blank_png(path: Path, width: int = 64, height: int = 64) -> None:
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + (b"\xff\xff\xff" * width) for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw_rows))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def _extract_uid_for_line(snapshot: str, *needles: str) -> str:
    for line in snapshot.splitlines():
        stripped = line.strip()
        if not stripped.startswith("@"):
            continue
        low = stripped.lower()
        if all(n.lower() in low for n in needles):
            return stripped.split()[0]
    return ""


def _extract_ocr_uid(ocr_out: str, needle: str) -> str:
    low_needle = needle.lower()
    for line in ocr_out.splitlines():
        if low_needle not in line.lower():
            continue
        m_bracket = re.search(r"\[(@o(?:cr)?\d+)\]", line)
        if m_bracket:
            return m_bracket.group(1)
        m_lead = re.match(r"^\s*(@o(?:cr)?\d+)\b", line)
        if m_lead:
            return m_lead.group(1)
    return ""


def _open_textedit_docs(paths: list[Path]) -> None:
    subprocess.run(
        ["/usr/bin/open", "-g", "-a", "TextEdit", *[str(p) for p in paths]],
        check=True,
        timeout=10.0,
    )
    time.sleep(0.6)


def _close_textedit_docs_by_prefix(prefix: str) -> None:
    apple_script = (
        'tell application "TextEdit"\n'
        "  repeat with w in (every window)\n"
        "    try\n"
        f'      if (name of w) starts with "{prefix}" then close w saving no\n'
        "    end try\n"
        "  end repeat\n"
        "end tell\n"
    )
    subprocess.run(
        ["/usr/bin/osascript", "-e", apple_script],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )


def _cg_cursor_and_warp() -> tuple[tuple[float, float], Any]:
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")

    class _CGPoint(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = _CGPoint
    cg.CFRelease.argtypes = [ctypes.c_void_p]
    cg.CFRelease.restype = None
    cg.CGWarpMouseCursorPosition.argtypes = [_CGPoint]
    cg.CGWarpMouseCursorPosition.restype = ctypes.c_int32

    ev = cg.CGEventCreate(None)
    if not ev:
        raise RuntimeError("CGEventCreate returned NULL")
    try:
        pt = cg.CGEventGetLocation(ev)
        cur = (float(pt.x), float(pt.y))
    finally:
        cg.CFRelease(ev)

    def _warp(x: float, y: float) -> None:
        cg.CGWarpMouseCursorPosition(_CGPoint(x, y))

    return cur, _warp


class TestMacOSE2EE5NativeAX(unittest.TestCase):
    """E5: macOS Calculator / TextEdit AX Background Control (Tier 1 & Tier 2)."""

    @tier_marker("tier1", "macos")
    def test_e5_t1_01_calculator_enumeration_snapshot(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                snap = rt.execute(
                    {
                        "code": (
                            'let calc = await cua.getApp("Calculator"); '
                            "return await calc.snapshot();"
                        )
                    }
                )
            rep = guard.stop()
            self.assertTrue(rep.focus_monitored, f"Guard not monitored: {rep}")
            self.assertEqual(rep.focus_changes, 0, f"Unexpected focus steal: {rep}")
            self.assertLessEqual(rep.cursor_moved_px, 1.0, f"Unexpected cursor drift: {rep}")
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

            header = snap.splitlines()[0] if snap else ""
            self.assertIn('app="Calculator"', header)
            self.assertRegex(header, r"\bpid=\d+\b")
            self.assertIn("win=", header)
            self.assertIn("els=", header)
            self.assertRegex(header, r"\bcrc=[0-9a-fA-F]+\b")
            self.assertIn("@a", snap)
            self.assertIn("button", snap)

    @tier_marker("tier1", "macos")
    def test_e5_t1_02_background_ax_calculator_actions(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                calc = rt.cua.getApp("Calculator")
                out = (
                    calc.pressKey("escape")
                    .click("7")
                    .click("Multiply")
                    .click("6")
                    .click("Equals")
                    .diff()
                )
            rep = guard.stop()

            self.assertNotIn("! errors:", out)
            self.assertIn("42", out)
            self.assertTrue(rep.focus_monitored)
            self.assertEqual(rep.focus_changes, 0)
            self.assertLessEqual(rep.cursor_moved_px, 1.0)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

    @tier_marker("tier1", "macos")
    def test_e5_t1_03_multi_window_selection_set_and_scroll_textedit(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, runtime_session() as rt:
            doc1 = env.root / "fmu_e2e_doc_alpha.txt"
            doc2 = env.root / "fmu_e2e_doc_beta.txt"
            doc1.write_text("ALPHA_INIT\n" + ("Line\n" * 30), encoding="utf-8")
            doc2.write_text("BETA_INIT\n", encoding="utf-8")
            _open_textedit_docs([doc1, doc2])
            try:
                with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                    w1 = rt.execute(
                        {
                            "surface": "app",
                            "app": "TextEdit",
                            "window": doc1.name,
                            "diff": False,
                        }
                    )
                    w2 = rt.execute(
                        {
                            "surface": "app",
                            "app": "TextEdit",
                            "window": doc2.name,
                            "diff": False,
                        }
                    )
                    self.assertIn(doc1.name, w1.splitlines()[0])
                    self.assertIn(doc2.name, w2.splitlines()[0])

                    idx1 = rt.execute(
                        {"surface": "app", "app": "TextEdit", "windowIndex": 1, "diff": False}
                    )
                    idx2 = rt.execute(
                        {"surface": "app", "app": "TextEdit", "windowIndex": 2, "diff": False}
                    )
                    self.assertNotEqual(idx1.splitlines()[0], idx2.splitlines()[0])

                    ta_uid = _extract_uid_for_line(w2, "textarea")
                    self.assertTrue(ta_uid.startswith("@a"), f"Missing textarea in TextEdit: {w2}")
                    ed = rt.cua.getApp("TextEdit", window=doc2.name)
                    mut_out = ed.set(ta_uid, "BETA_UPDATED_AX").scroll(dy=-120).diff()
                rep = guard.stop()

                self.assertNotIn("! errors:", mut_out)
                self.assertIn("BETA_UPDATED_AX", mut_out)
                self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")
            finally:
                _close_textedit_docs_by_prefix("fmu_e2e_doc_")

    @tier_marker("tier1", "macos")
    def test_e5_t1_04_unchanged_crc_and_mutated_diffs(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "key", "name": "escape"}],
                    "diff": False,
                }
            )
            unchanged = rt.execute({"surface": "app", "app": "Calculator", "diff": True})
            self.assertIn("= unchanged (crc=", unchanged)

            mutated = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "click", "name": "5"}],
                    "diff": True,
                }
            )
            self.assertNotIn("= unchanged", mutated)
            self.assertTrue(
                any(line.startswith(("~ ", "+ ", "- ")) for line in mutated.splitlines()),
                f"Expected delta lines in Calculator diff: {mutated}",
            )

            unchanged_after = rt.execute({"surface": "app", "app": "Calculator", "diff": True})
            self.assertIn("= unchanged (crc=", unchanged_after)

    @tier_marker("tier1", "macos")
    def test_e5_t1_06_process_kill_relaunch_recovery_and_query(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "key", "name": "escape"}],
                }
            )
            snap = rt.execute({"surface": "app", "app": "Calculator", "diff": False})
            seven_uid = _extract_uid_for_line(snap, 'button "7"')
            self.assertTrue(seven_uid.startswith("@a"), f"Missing button 7 UID in: {snap}")

            filtered = rt.execute({"surface": "app", "app": "Calculator", "query": "7"})
            self.assertIn('"7"', filtered)
            self.assertNotIn('"Equals"', filtered)

            unchanged = rt.execute({"surface": "app", "app": "Calculator", "diff": True})
            self.assertIn("= unchanged (crc=", unchanged)

            subprocess.run(["killall", "-9", "Calculator"], capture_output=True, check=False)
            recovered = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [
                        {"op": "click", "uid": seven_uid},
                        {"op": "click", "name": "Multiply"},
                        {"op": "click", "name": "6"},
                        {"op": "click", "name": "Equals"},
                    ],
                    "diff": True,
                }
            )
            self.assertNotIn("! errors:", recovered)
            self.assertIn("42", recovered)

    @tier_marker("tier2", "macos")
    def test_e5_t2_01_unsupported_non_main_and_op_anti_fallback(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, runtime_session() as rt:
            doc_a = env.root / "fmu_e2e_nonmain_a.txt"
            doc_b = env.root / "fmu_e2e_nonmain_b.txt"
            doc_a.write_text("MAIN_DOC_TEXT\n", encoding="utf-8")
            doc_b.write_text("SECONDARY_DOC_TEXT\n", encoding="utf-8")
            _open_textedit_docs([doc_a, doc_b])
            try:
                w_a = rt.execute(
                    {"surface": "app", "app": "TextEdit", "window": doc_a.name, "diff": False}
                )
                w_b = rt.execute(
                    {"surface": "app", "app": "TextEdit", "window": doc_b.name, "diff": False}
                )
                non_main_doc = doc_a.name if "main=false" in w_a.splitlines()[0] else doc_b.name
                if "main=false" not in w_a.splitlines()[0] and "main=false" not in w_b.splitlines()[0]:
                    non_main_doc = doc_a.name

                with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                    bad_op = rt.execute(
                        {
                            "surface": "app",
                            "app": "Calculator",
                            "steps": [{"op": "teleport"}],
                        }
                    )
                    self.assertIn("! errors:", bad_op)
                    self.assertIn("unsupported op", bad_op.lower())

                    key_nonmain = rt.execute(
                        {
                            "surface": "app",
                            "app": "TextEdit",
                            "window": non_main_doc,
                            "steps": [{"op": "key", "name": "a"}],
                        }
                    )
                    self.assertIn("! errors:", key_nonmain)
                    self.assertIn("non-main", key_nonmain.lower())

                    type_nonmain = rt.execute(
                        {
                            "surface": "app",
                            "app": "TextEdit",
                            "window": non_main_doc,
                            "steps": [{"op": "type", "value": "should-not-leak"}],
                        }
                    )
                    self.assertIn("! errors:", type_nonmain)
                    self.assertIn("non-main", type_nonmain.lower())
                rep = guard.stop()

                self.assertTrue(rep.focus_monitored)
                self.assertEqual(rep.focus_changes, 0)
                self.assertLessEqual(rep.cursor_moved_px, 1.0)
                self.assertTrue(rep.passed_background_invariant, f"Focus steal detected: {rep}")
            finally:
                _close_textedit_docs_by_prefix("fmu_e2e_nonmain_")

    @tier_marker("tier2", "macos")
    def test_e5_t2_02_missing_app_nonexistent_app_and_invalid_window(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            miss_app = rt.execute({"surface": "app"})
            self.assertIn("Error:", miss_app)
            self.assertIn("app", miss_app.lower())

            no_app = rt.execute({"surface": "app", "app": "NonExistentMacApp_XYZ_999"})
            self.assertIn("Error: app not found", no_app)

            bad_win = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "window": "Nonexistent Calculator Window XYZ",
                }
            )
            self.assertIn("Error:", bad_win)
            self.assertIn("window", bad_win.lower())

            bad_idx = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "windowIndex": 999,
                }
            )
            self.assertIn("Error:", bad_idx)
            self.assertIn("out of range", bad_idx.lower())

    @tier_marker("tier2", "macos")
    def test_e5_t2_03_stale_closed_window_and_invalid_set_target(self) -> None:
        with E2EEnv() as env, runtime_session() as rt:
            doc = env.root / "fmu_e2e_stale_doc.txt"
            doc.write_text("STALE_DOC\n", encoding="utf-8")
            _open_textedit_docs([doc])
            ed = rt.cua.getApp("TextEdit", window=doc.name)
            self.assertIn(doc.name, ed.initial_state)

            _close_textedit_docs_by_prefix("fmu_e2e_stale_doc")
            time.sleep(0.2)

            t0 = time.perf_counter()
            stale_out = ed.scroll(dy=-50).diff()
            self.assertLess(time.perf_counter() - t0, 10.0)
            self.assertTrue(
                "Error:" in stale_out or "! errors:" in stale_out,
                f"Expected explicit stale window error, got: {stale_out!r}",
            )

            non_editable = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "set", "name": "7", "value": "99"}],
                }
            )
            self.assertIn("! errors:", non_editable)

    @tier_marker("tier2", "macos")
    def test_e5_t2_04_missing_target_nonexistent_uid_and_upload_on_app(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            miss_target = rt.execute(
                {"surface": "app", "app": "Calculator", "steps": [{"op": "click"}]}
            )
            self.assertIn("! errors:", miss_target)
            self.assertIn("missing target", miss_target.lower())

            bad_uid = rt.execute(
                {"surface": "app", "app": "Calculator", "steps": [{"op": "click", "uid": "@a9999"}]}
            )
            self.assertIn("! errors:", bad_uid)
            self.assertIn("not found", bad_uid.lower())

            upload_err = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "upload", "uid": "@a1", "files": ["dummy.txt"]}],
                }
            )
            self.assertIn("! errors:", upload_err)
            self.assertIn('surface="web"', upload_err)

    @tier_marker("tier2", "macos")
    def test_e5_t2_06_missing_step_parameters_explicit_errors(self) -> None:
        with E2EEnv(), runtime_session() as rt:
            no_val = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "set", "name": "7"}],
                }
            )
            self.assertIn("! errors:", no_val)
            self.assertIn("value", no_val.lower())

            no_key = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "key"}],
                }
            )
            self.assertIn("! errors:", no_key)
            self.assertIn("key", no_key.lower())

            empty_menu = rt.execute(
                {
                    "surface": "app",
                    "app": "Calculator",
                    "steps": [{"op": "menu", "path": []}],
                }
            )
            self.assertIn("! errors:", empty_menu)
            self.assertIn("menu", empty_menu.lower())

    @tier_marker("tier2", "macos")
    def test_e5_t2_07_browser_app_axwebarea_pruning_boundary(self) -> None:
        with E2EEnv(), E2EFixtureServer() as server, RealCdpBrowser() as cdp, runtime_session() as rt:
            tab = rt.cua.createBrowserTab("chrome", server.url("/orders"))
            self.assertIn("Enterprise Order Management", tab.snapshot())

            exe_path = str(cdp.executable_path or "")
            app_name = "Google Chrome"
            if "Microsoft Edge" in exe_path:
                app_name = "Microsoft Edge"
            elif "Chromium" in exe_path:
                app_name = "Chromium"

            pruned = rt.execute({"surface": "app", "app": app_name, "diff": False})
            self.assertIn("# web_area: pruned", pruned)
            self.assertNotIn("Inspect #ORD-425", pruned)

            full = rt.execute(
                {"surface": "app", "app": app_name, "fullPage": True, "diff": False}
            )
            self.assertNotIn("# web_area: pruned", full)


class TestMacOSE2EE6ScreenshotAndOCR(unittest.TestCase):
    """E6: macOS ScreenCaptureKit Background Screenshot & Vision OCR."""

    @tier_marker("tier1", "macos")
    def test_e6_t1_02_screencapturekit_background_screenshot(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, runtime_session() as rt:
            shot_file = env.root / "calc_sck.png"
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                calc = rt.cua.getApp("Calculator")
                saved_path = calc.pressKey("escape").click("9").screenshotValue(str(shot_file))
                ocr_img = rt.mac.execute({"imagePath": saved_path})
            rep = guard.stop()

            self.assertEqual(Path(saved_path).resolve(), shot_file.resolve())
            self.assertTrue(shot_file.is_file())
            w, h = _parse_png_info(shot_file)
            self.assertGreaterEqual(w, 150)
            self.assertGreaterEqual(h, 200)
            self.assertGreater(shot_file.stat().st_size, 1024)
            self.assertIn("# image-ocr count=", ocr_img)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

    @tier_marker("tier1", "macos")
    def test_e6_t1_03_vision_ocr_and_ocr_uid_click_plus_image_boundaries(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                rt.execute(
                    {
                        "surface": "app",
                        "app": "Calculator",
                        "steps": [{"op": "key", "name": "escape"}],
                    }
                )
                ocr_out = rt.execute(
                    {
                        "surface": "app",
                        "app": "Calculator",
                        "steps": [{"op": "ocr"}],
                    }
                )
                self.assertIn("[ocr:", ocr_out)
                self.assertIn("@ocr text", ocr_out)

                ocr_uid = _extract_ocr_uid(ocr_out, '"8"') or _extract_ocr_uid(ocr_out, '"7"')
                self.assertTrue(ocr_uid, f"Expected @oN OCR UID in Calculator OCR: {ocr_out}")
                click_out = rt.execute(
                    {
                        "surface": "app",
                        "app": "Calculator",
                        "steps": [{"op": "click", "uid": ocr_uid}],
                        "diff": True,
                    }
                )
                self.assertNotIn("! errors:", click_out)
            rep = guard.stop()
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

            missing = rt.mac.execute({"imagePath": str(env.root / "missing.png")})
            self.assertIn("Error: unable to load image", missing)

            corrupt = env.root / "corrupt.png"
            corrupt.write_bytes(b"NOT_A_PNG")
            self.assertIn("Error: unable to load image", rt.mac.execute({"imagePath": str(corrupt)}))

            blank = env.root / "blank.png"
            _write_blank_png(blank, 64, 64)
            self.assertIn("# image-ocr count=0", rt.mac.execute({"imagePath": str(blank)}))


class TestMacOSE2EE7GuardAndParallel(unittest.TestCase):
    """E7 & E2+E7: macOS BackgroundIntrusionGuard & Mixed Web+App Parallel."""

    @tier_marker("tier1", "macos")
    def test_e7_t1_04_macos_background_intrusion_guard_passes(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), E2EFixtureServer() as server, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                tab = rt.cua.createBrowserTab("headless", server.url("/forms"))
                tab.fill("Full Name", "macOS Guard Pass").diff()
                calc = rt.cua.getApp("Calculator")
                calc.pressKey("escape").click("4").click("Add").click("5").click("Equals").diff()
            rep = guard.stop()

            self.assertTrue(rep.focus_monitored)
            self.assertEqual(rep.focus_probe_failures, 0)
            self.assertEqual(rep.focus_changes, 0)
            self.assertLessEqual(rep.cursor_moved_px, 1.0)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

    @tier_marker("tier2", "macos")
    def test_e7_t2_03_macos_guard_detects_focus_and_cursor_intrusion(self) -> None:
        GuardCls = _guard_cls()
        subprocess.run(
            ["/usr/bin/osascript", "-e", 'tell application "Finder" to activate'],
            check=True,
            timeout=10.0,
        )
        time.sleep(0.2)

        with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as focus_guard:
            time.sleep(0.12)
            subprocess.run(
                ["/usr/bin/osascript", "-e", 'tell application "Calculator" to activate'],
                check=True,
                timeout=10.0,
            )
            time.sleep(0.25)
        focus_rep = focus_guard.stop()
        self.assertTrue(focus_rep.focus_monitored)
        self.assertGreaterEqual(focus_rep.focus_changes, 1)
        self.assertFalse(focus_rep.passed_background_invariant)

        orig_pos, warp_fn = _cg_cursor_and_warp()
        try:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as cursor_guard:
                time.sleep(0.10)
                warp_fn(orig_pos[0] + 45.0, orig_pos[1] + 45.0)
                time.sleep(0.15)
            cursor_rep = cursor_guard.stop()
            self.assertGreater(cursor_rep.cursor_moved_px, 1.0)
            self.assertFalse(cursor_rep.passed_background_invariant)
        finally:
            warp_fn(orig_pos[0], orig_pos[1])

    @tier_marker("tier3", "macos")
    def test_tier3_e2_e7_parallel_tab_and_calculator_under_guard(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv(), E2EFixtureServer() as server, runtime_session() as rt:
            with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                par_out = rt.execute_parallel(
                    [
                        {
                            "agent": "mac-web",
                            "code": (
                                f'let tab = await cua.createBrowserTab("headless", "{server.url("/pricing")}"); '
                                'await tab.moveCursor("Generate Quote Token"); '
                                'await tab.click("Generate Quote Token");'
                            ),
                        },
                        {
                            "agent": "mac-app",
                            "code": (
                                'let calc = await cua.getApp("Calculator"); '
                                'await calc.pressKey("escape"); '
                                'await calc.moveCursor("9"); '
                                'await calc.click("9"); '
                                'await calc.click("Multiply"); '
                                'await calc.click("9"); '
                                'await calc.click("Equals");'
                            ),
                        },
                    ]
                )
                cursors = rt.get_cursors()
            rep = guard.stop()

            self.assertIn("=== [mac-web] ===", par_out)
            self.assertIn("ENT-1000-OK", par_out)
            self.assertIn("=== [mac-app] ===", par_out)
            self.assertIn("81", par_out)
            self.assertIn('agent="mac-web" surface=web', cursors)
            self.assertIn('agent="mac-app" surface=app app="Calculator"', cursors)
            self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")


class TestMacOSE2ETier4Workflows(unittest.TestCase):
    """Tier 4: macOS Real-World Native + Web Multi-Agent Swarm."""

    @tier_marker("tier4", "macos")
    def test_wf03_macos_native_and_web_multi_agent_swarm(self) -> None:
        GuardCls = _guard_cls()
        with E2EEnv() as env, E2EFixtureServer() as server:
            po_file = env.root / "wf03_po.txt"
            po_file.write_text("WF03_SIGNED_ORDER_PO\n", encoding="utf-8")

            with runtime_session() as rt:
                with GuardCls(hz=50.0, cursor_tolerance_px=1.0) as guard:
                    par_out = rt.execute_parallel(
                        [
                            {
                                "agent": "orders-agent",
                                "code": (
                                    f'let ord = await cua.createBrowserTab("headless", "{server.url("/orders")}"); '
                                    'await ord.click("Inspect #ORD-409"); '
                                    f'await ord.upload("Attach signed PO", "{po_file}"); '
                                    'await ord.callTool("approveOrder", '
                                    '{orderId: 409, query: "Enterprise", status: "pending", '
                                    'priority: true, tier: "express", note: "WF03 Swarm"});'
                                ),
                            },
                            {
                                "agent": "pricing-agent",
                                "code": (
                                    f'let cvs = await cua.createBrowserTab("headless", "{server.url("/canvas")}"); '
                                    "let audit = cvs.layoutAudit([375, 1024]); "
                                    'print("AUDIT_CLEAN=" + str(audit["clean"])); '
                                    'await cvs.click("Deploy Cluster");'
                                ),
                            },
                            {
                                "agent": "app-agent",
                                "code": (
                                    'let calc = await cua.getApp("Calculator"); '
                                    'await calc.pressKey("escape"); '
                                    'await calc.click("7"); '
                                    'await calc.click("Multiply"); '
                                    'await calc.click("6"); '
                                    'await calc.click("Equals");'
                                ),
                            },
                        ]
                    )
                    cursors = rt.get_cursors()
                    sessions = rt.execute({"agentSessions": True})
                    closed = rt.execute({"closeMyTabs": {"all": True}})
                rep = guard.stop()

                self.assertIn("=== [orders-agent] ===", par_out)
                self.assertIn("APPROVED #ORD-409 (express)", par_out)
                self.assertIn("=== [pricing-agent] ===", par_out)
                self.assertIn("AUDIT_CLEAN=", par_out)
                self.assertIn("DEPLOY_CLUSTER_OK", par_out)
                self.assertIn("=== [app-agent] ===", par_out)
                self.assertIn("42", par_out)
                self.assertIn('agent="orders-agent" surface=web', cursors)
                self.assertIn('agent="pricing-agent" surface=web', cursors)
                self.assertIn('agent="app-agent" surface=app app="Calculator"', cursors)
                self.assertIn("# agent sessions", sessions)
                self.assertIn("# web agent tabs closed", closed)
                self.assertTrue(rep.passed_background_invariant, f"Intrusion detected: {rep}")

            # Also verify concurrent CLI warm-daemon calls across web + native Calculator
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_web = pool.submit(
                    run_cli,
                    json.dumps(
                        {
                            "agent": "cli-web",
                            "code": (
                                f'let t = await cua.createBrowserTab("headless", "{server.url("/pricing")}"); '
                                'await t.click("Generate Quote Token");'
                            ),
                        }
                    ),
                    env=env,
                )
                f_app = pool.submit(
                    run_cli,
                    json.dumps(
                        {
                            "agent": "cli-app",
                            "surface": "app",
                            "app": "Calculator",
                            "steps": [
                                {"op": "key", "name": "escape"},
                                {"op": "click", "name": "8"},
                                {"op": "click", "name": "Multiply"},
                                {"op": "click", "name": "5"},
                                {"op": "click", "name": "Equals"},
                            ],
                        }
                    ),
                    env=env,
                )
                rw = f_web.result(timeout=45.0)
                ra = f_app.result(timeout=45.0)
            self.assertEqual(rw.returncode, 0, rw.stderr)
            self.assertIn("ENT-1000-OK", rw.stdout)
            self.assertEqual(ra.returncode, 0, ra.stderr)
            self.assertIn("40", ra.stdout)
            shut = run_cli("--shutdown", env=env)
            self.assertEqual(shut.returncode, 0, shut.stderr)


class TestMacOSE2EE8LiveViewAndCompat(unittest.TestCase):
    """E8 macOS-only: --live-view CLI persistence and fmu.mac_engine compat shim."""

    @tier_marker("tier1", "macos")
    def test_e8_t1_06_macos_live_view_cli_persistence_and_compat_shim(self) -> None:
        import tempfile
        from fmu.mac_engine import MacNativeEngine, interruptible_sleep as shim_sleep
        from fmu.prefs import load_prefs
        from fmu.stop_control import interruptible_sleep as canonical_sleep

        self.assertIs(shim_sleep, canonical_sleep)
        self.assertTrue(callable(getattr(MacNativeEngine, "execute", None)))

        with tempfile.TemporaryDirectory(prefix="fmu-e2e-ax-") as sock_tmp:
            ax_sock = Path(sock_tmp) / "ax.sock"
            with E2EEnv(env_overrides={"FMU_AX_SOCK": str(ax_sock)}) as env:
                try:
                    lv_off = run_cli("--live-view", "off", env=env)
                    self.assertEqual(lv_off.returncode, 0, lv_off.stderr)
                    self.assertIn("liveView=false", lv_off.stdout)
                    self.assertTrue(env.prefs_path.is_file(), f"Missing isolated prefs at {env.prefs_path}")
                    self.assertIs(load_prefs().get("liveView"), False)

                    st_off = run_cli("--status", env=env)
                    self.assertEqual(st_off.returncode, 0, st_off.stderr)
                    self.assertIn("liveView=false", st_off.stdout)

                    lv_on = run_cli("--live-view", "on", env=env)
                    self.assertEqual(lv_on.returncode, 0, lv_on.stderr)
                    self.assertIn("liveView=true", lv_on.stdout)
                    self.assertIs(load_prefs().get("liveView"), True)

                    st_on = run_cli("--status", env=env)
                    self.assertEqual(st_on.returncode, 0, st_on.stderr)
                    self.assertIn("liveView=true", st_on.stdout)
                finally:
                    MacNativeEngine(socket_path=str(ax_sock)).shutdown(stop_daemon=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
