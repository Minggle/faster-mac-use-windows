# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Regression tests for tightened native macOS AX blind-spot recovery, exact-window capture, and safety guards."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = str(ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


CANVAS_FIXTURE_SWIFT = r"""
import AppKit
import Foundation

final class CanvasView: NSView {
    var swapped = false
    var isDecoy = false

    override var isFlipped: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func isAccessibilityElement() -> Bool { false }
    override func accessibilityChildren() -> [Any]? { [] }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.white.setFill()
        dirtyRect.fill()

        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.boldSystemFont(ofSize: 20),
            .foregroundColor: NSColor.black,
        ]
        let items: [(String, NSRect)]
        if isDecoy {
            items = [
                ("Decoy Target", NSRect(x: 40, y: 40, width: 240, height: 40)),
                ("Export Canvas", NSRect(x: 40, y: 120, width: 240, height: 40)),
            ]
        } else {
            let primaryLabel = swapped ? "Swapped Label" : "Export Canvas"
            items = [
                (primaryLabel, NSRect(x: 36, y: 24, width: 260, height: 38)),
                ("Do Not Save", NSRect(x: 36, y: 86, width: 220, height: 38)),
                ("Duplicate", NSRect(x: 36, y: 148, width: 150, height: 38)),
                ("Duplicate", NSRect(x: 240, y: 148, width: 150, height: 38)),
                ("Unrelated Secret Banner", NSRect(x: 36, y: 212, width: 340, height: 38)),
            ]
        }
        for (text, rect) in items {
            NSColor(white: 0.92, alpha: 1.0).setFill()
            rect.fill()
            NSString(string: text).draw(in: rect.insetBy(dx: 8, dy: 6), withAttributes: attrs)
        }
    }
}

let args = CommandLine.arguments
let clickLogURL = URL(fileURLWithPath: args[1])
let swapTriggerURL = args.count > 2 ? URL(fileURLWithPath: args[2]) : nil
let closeTriggerURL = args.count > 3 ? URL(fileURLWithPath: args[3]) : nil
let app = NSApplication.shared
app.setActivationPolicy(.accessory)

let win = NSWindow(
    contentRect: NSRect(x: 160, y: 180, width: 460, height: 300),
    styleMask: [.titled, .closable, .miniaturizable, .resizable],
    backing: .buffered,
    defer: false
)
win.title = "CanvasFixture179"
let view = CanvasView(frame: win.contentView!.bounds)
view.autoresizingMask = [.width, .height]
win.contentView = view
win.orderBack(nil)

let decoyWin = NSWindow(
    contentRect: NSRect(x: 640, y: 180, width: 360, height: 220),
    styleMask: [.titled, .closable, .miniaturizable],
    backing: .buffered,
    defer: false
)
decoyWin.title = "DecoyWindow179"
let decoyView = CanvasView(frame: decoyWin.contentView!.bounds)
decoyView.isDecoy = true
decoyView.autoresizingMask = [.width, .height]
decoyWin.contentView = decoyView
decoyWin.orderBack(nil)

func appendLog(_ line: String) {
    if let data = line.data(using: .utf8) {
        if FileManager.default.fileExists(atPath: clickLogURL.path) {
            if let h = try? FileHandle(forWritingTo: clickLogURL) {
                h.seekToEndOfFile()
                h.write(data)
                try? h.close()
            }
        } else {
            try? data.write(to: clickLogURL, options: .atomic)
        }
    }
}

NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { ev in
    let pt = ev.locationInWindow
    let contentRect = win.contentRect(forFrameRect: win.frame)
    let relX = pt.x - contentRect.origin.x
    let relY = (contentRect.origin.y + contentRect.height) - pt.y
    appendLog(String(format: "click %.1f %.1f\n", relX, relY))
    return ev
}
NSEvent.addLocalMonitorForEvents(matching: .keyDown) { ev in
    appendLog("key \(ev.characters ?? "")\n")
    return ev
}

let timer = Timer.scheduledTimer(withTimeInterval: 0.03, repeats: true) { _ in
    if let swapURL = swapTriggerURL, FileManager.default.fileExists(atPath: swapURL.path), !view.swapped {
        view.swapped = true
        view.needsDisplay = true
        view.displayIfNeeded()
    }
    if let closeURL = closeTriggerURL, FileManager.default.fileExists(atPath: closeURL.path), win.isVisible {
        win.orderOut(nil)
    }
}
RunLoop.main.add(timer, forMode: .common)

DispatchQueue.main.async {
    print("READY \(ProcessInfo.processInfo.processIdentifier) \(win.windowNumber) \(decoyWin.windowNumber)")
    fflush(stdout)
}
app.run()
"""


def _send_ax_json(sock_path: str, payload: dict[str, object], timeout: float = 15.0) -> str:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        chunks: list[bytes] = []
        while True:
            buf = s.recv(16384)
            if not buf:
                break
            chunks.append(buf)
        return b"".join(chunks).decode("utf-8", errors="replace").strip()
    finally:
        s.close()


def _probe_macos_permissions() -> tuple[bool, bool]:
    if sys.platform != "darwin":
        return (False, False)
    proc = subprocess.run(
        [
            "swift",
            "-e",
            "import ApplicationServices; import CoreGraphics; "
            'print("\\(AXIsProcessTrusted()) \\(CGPreflightScreenCaptureAccess())")',
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return (False, False)
    parts = proc.stdout.strip().split()
    if len(parts) != 2:
        return (False, False)
    return (parts[0] == "true", parts[1] == "true")


class TestNativeBlindSpotContracts(unittest.TestCase):
    def test_no_permission_prompts_or_guessed_provider_probes(self) -> None:
        swift_src = (ROOT / "src" / "fmu" / "native" / "fmu_ax.swift").read_text(encoding="utf-8")
        self.assertNotIn("CGRequestScreenCaptureAccess", swift_src)
        exec_idx = swift_src.index("func executeRequest(_ req: BatchRequest)")
        trust_idx = swift_src.index("if !AXIsProcessTrusted()", exec_idx)
        find_idx = swift_src.index("guard var app = findApp(", exec_idx)
        self.assertLess(trust_idx, find_idx)

        # Ensure exact-window capture never falls back to another window when requireExactWindow=true
        cap_start = swift_src.index("func captureAppWindowCGImage(")
        cap_end = swift_src.index("func saveAppWindowScreenshot(", cap_start)
        cap_body = swift_src[cap_start:cap_end]
        self.assertIn("if requireExactWindow {", cap_body)
        self.assertIn("targetWin = exactWin", cap_body)

        for rel in ("src/fmu/native/fmu_ax.swift", "src/fmu/cua_runtime.py", "src/fmu/mac_engine.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("/Applications/ChatGPT.app", text)
            self.assertNotIn("com.openai.codex", text)

    def test_app_handle_ocr_value_preserves_blindspot_and_recovery_lines(self) -> None:
        from fmu.cua_runtime import AppHandle

        class _FakeMac:
            def execute(self, req: dict[str, object]) -> str:
                return (
                    '# app="CanvasApp" pid=1 win="CanvasApp" els=3 crc=12345678 obs=1 ms=4.2\n'
                    '# ax_blind reason="window_chrome_only" content_els=0 chrome_els=3 screen_recording=denied recovery="grant Screen Recording"\n'
                    '[ocr: 0 pixel text blocks, source=AX fallback (partial), labels=1. Screen Recording denied]\n'
                    '@ax-text "Close" (20,20)\n'
                    "= unchanged"
                )

        class _FakeRuntime:
            mac = _FakeMac()

        app = AppHandle(_FakeRuntime(), "CanvasApp", defer_init=True)
        out = app.ocrValue()
        self.assertIn('# ax_blind reason="window_chrome_only"', out)
        self.assertIn("source=AX fallback (partial)", out)
        self.assertIn('@ax-text "Close" (20,20)', out)
        self.assertNotIn("= unchanged", out)

    def test_mcp_schema_and_tracked_skills_honest_handoff_no_overclaims(self) -> None:
        from fmu.cua_runtime import MCP_TOOL_SCHEMA

        code_desc = MCP_TOOL_SCHEMA["inputSchema"]["properties"]["code"]["description"]
        self.assertIn("# ax_blind", code_desc)
        self.assertIn("app.ocr()", code_desc)
        self.assertIn("manual Skydive", code_desc)
        props = set(MCP_TOOL_SCHEMA["inputSchema"]["properties"].keys())
        self.assertFalse(any("skydive" in p.lower() or "blind" in p.lower() for p in props))

        br_paths = [
            ROOT / "skills" / "browser-routing" / "SKILL.md",
            ROOT / ".agents" / "skills" / "browser-routing" / "SKILL.md",
            ROOT / "src" / "fmu" / "bundle" / "skills" / "browser-routing" / "SKILL.md",
        ]
        base = br_paths[0].read_text(encoding="utf-8")
        for p in br_paths[1:]:
            self.assertEqual(p.read_text(encoding="utf-8"), base)
        self.assertIn("# ax_blind", base)
        self.assertIn("no CLI/MCP API", base)
        self.assertIn("only if exposed", base)
        self.assertNotIn("zero screenshots on ordinary reads", base.lower())

        mac_skill = (ROOT / "skills" / "mac-background-use" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("# ax_blind", mac_skill)
        self.assertIn("AXIsProcessTrusted=false", mac_skill)
        self.assertIn("no CLI/MCP API", mac_skill)
        self.assertNotIn("ordinary reads take no screenshots", mac_skill.lower())

    @unittest.skipUnless(sys.platform == "darwin", "macOS Swift compiler required")
    def test_swift_exact_matching_window_identity_and_safety_guards(self) -> None:
        src = (ROOT / "src" / "fmu" / "native" / "fmu_ax.swift").read_text(encoding="utf-8")

        def section(start: str, end: str) -> str:
            s_idx = src.index(start)
            e_idx = src.index(end, s_idx)
            return src[s_idx:e_idx]

        swift = "\n".join(
            [
                "import Cocoa",
                section("struct NodeRecord", "func parseNormalizedAxUid"),
                section("// MARK: - AX Blind-Spot & OCR Recovery", "func invokeMenuBar("),
                r"""
let winFrame = CGRect(x: 100, y: 100, width: 800, height: 600)
let chromeNodes = [
    NodeRecord(uid: "@a1", structKey: "k1", role: "button", label: "Close", value: "", enabled: true, x: 112, y: 112, w: 14, h: 14),
    NodeRecord(uid: "@a2", structKey: "k2", role: "button", label: "Minimize", value: "", enabled: true, x: 132, y: 112, w: 14, h: 14),
    NodeRecord(uid: "@a3", structKey: "k3", role: "button", label: "Full Screen", value: "", enabled: true, x: 152, y: 112, w: 14, h: 14),
    NodeRecord(uid: "@a4", structKey: "k4", role: "statictext", label: "Canvas Studio", value: "", enabled: true, x: 420, y: 112, w: 120, h: 16),
]

// 1. Missing Accessibility permission is NEVER classified as AX-blind
precondition(
    classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: false, prunedBrowserWebArea: false, continuityMode: false)
    == .axPermissionDenied
)
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: false, prunedBrowserWebArea: false, continuityMode: false)
    == .axPermissionDenied
)

// 2. Pruned browser web area & Continuity are NOT classified as generic AX-blind
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: true, continuityMode: false)
    == .prunedBrowserWebArea
)
precondition(
    classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "iPhone Mirroring", axTrusted: true, prunedBrowserWebArea: false, continuityMode: true)
    == .continuityStream
)

// 3. Electron / custom canvas with chrome-only titlebar is AX-blind
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .axBlind(reason: "window_chrome_only", chromeNodeCount: 4, contentNodeCount: 0)
)
precondition(
    classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .axBlind(reason: "empty_ax_tree", chromeNodeCount: 0, contentNodeCount: 0)
)

// 4. Healthy native app & body dialog Close button & tiny window remain healthy
let bodyBtn = NodeRecord(uid: "@a5", structKey: "k5", role: "button", label: "Export", value: "", enabled: true, x: 200, y: 300, w: 90, h: 32)
precondition(
    classifyAXSurface(nodes: chromeNodes + [bodyBtn], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .healthy
)
let bodyClose = NodeRecord(uid: "@a6", structKey: "k6", role: "button", label: "Close", value: "", enabled: true, x: 400, y: 360, w: 96, h: 32)
precondition(
    classifyAXSurface(nodes: [bodyClose], winFrame: winFrame, winTitle: "Alert", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .healthy
)
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: CGRect(x: 100, y: 100, width: 160, height: 100), winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .healthy
)

// 5. Window-identity and freshness checks for explicit @oN cache
let freshMeta = OCRSnapshotMeta(pid: 42, windowID: 101, winTitle: "Canvas Studio", frame: winFrame, mutatedSinceCapture: false)
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveWindowID: 101, liveTitle: "Canvas Studio", liveFrame: winFrame, hasRecords: true) == .fresh)
precondition(evaluateOCRCacheFreshness(meta: nil, currentPid: 42, liveWindowID: 101, liveTitle: "Canvas Studio", liveFrame: winFrame, hasRecords: false) == .missing)
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 99, liveWindowID: 101, liveTitle: "Canvas Studio", liveFrame: winFrame, hasRecords: true) == .stale(reason: "app_restarted"))
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveWindowID: 202, liveTitle: "Canvas Studio", liveFrame: winFrame, hasRecords: true) == .stale(reason: "window_changed"))
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveWindowID: kCGNullWindowID, liveTitle: "Canvas Studio", liveFrame: winFrame, hasRecords: true) == .stale(reason: "window_changed"))
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveWindowID: 101, liveTitle: "Other Window", liveFrame: winFrame, hasRecords: true) == .stale(reason: "window_title_changed"))
let mutatedMeta = OCRSnapshotMeta(pid: 42, windowID: 101, winTitle: "Canvas Studio", frame: winFrame, mutatedSinceCapture: true)
precondition(evaluateOCRCacheFreshness(meta: mutatedMeta, currentPid: 42, liveWindowID: 101, liveTitle: "Canvas Studio", liveFrame: winFrame, hasRecords: true) == .stale(reason: "mutated_since_ocr"))
let movedFrame = CGRect(x: 140, y: 100, width: 800, height: 600)
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveWindowID: 101, liveTitle: "Canvas Studio", liveFrame: movedFrame, hasRecords: true) == .stale(reason: "window_frame_changed"))
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveWindowID: 101, liveTitle: "Canvas Studio", liveFrame: .zero, hasRecords: true) == .stale(reason: "window_unavailable"))

// 6. Live pre-dispatch verification checks
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: 101,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: winFrame, clickPoint: CGPoint(x: 200, y: 200)
    ) == nil
)
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: false, capturedWindowID: 101, liveWindowID: 101,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: winFrame, clickPoint: CGPoint(x: 200, y: 200)
    ) == "app_not_alive"
)
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: 202,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: winFrame, clickPoint: CGPoint(x: 200, y: 200)
    ) == "window_identity_changed"
)
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: 101,
        expectedTitle: "Canvas", liveTitle: "Wrong",
        capturedFrame: winFrame, liveFrame: winFrame, clickPoint: CGPoint(x: 200, y: 200)
    ) == "window_title_changed"
)
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: 101,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: movedFrame, clickPoint: CGPoint(x: 200, y: 200)
    ) == "window_frame_changed"
)
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: 101,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: winFrame, clickPoint: CGPoint(x: 1500, y: 200)
    ) == "target_out_of_bounds"
)

// 7. Exact normalized matching ONLY by default (Save NEVER clicks Do Not Save!)
let ocrRecs = [
    NodeRecord(uid: "@o1", structKey: "o1", role: "ocr", label: "Export   Canvas", value: "", enabled: true, x: 140, y: 160, w: 160, h: 30),
    NodeRecord(uid: "@o2", structKey: "o2", role: "ocr", label: "Do Not Save", value: "", enabled: true, x: 140, y: 220, w: 160, h: 30),
    NodeRecord(uid: "@o3", structKey: "o3", role: "ocr", label: "Duplicate", value: "", enabled: true, x: 140, y: 280, w: 100, h: 30),
    NodeRecord(uid: "@o4", structKey: "o4", role: "ocr", label: "Duplicate", value: "", enabled: true, x: 340, y: 280, w: 100, h: 30),
    NodeRecord(uid: "@o5", structKey: "o5", role: "ocr", label: "Offscreen", value: "", enabled: true, x: 1400, y: 900, w: 90, h: 30),
]
// Substring-only MUST fail when allowSubstring=false (default)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Save", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Export", liveFrame: winFrame) == .notFound)
// Normalized exact match succeeds
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "  export canvas ", liveFrame: winFrame) == .matched(ocrRecs[0]))
// Duplicate exact match fails as ambiguous
if case .ambiguous(_, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Duplicate", liveFrame: winFrame) {
    precondition(m.count == 2)
} else {
    preconditionFailure("Expected ambiguous match for Duplicate")
}
// Alternation matching two distinct exact labels is also ambiguous
if case .ambiguous(_, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Export Canvas|Do Not Save", liveFrame: winFrame) {
    precondition(m.count == 2)
} else {
    preconditionFailure("Expected ambiguous match for multi-match alternation")
}
// Out of bounds rejected
precondition(matchOCRTargetSafely(records: ocrRecs, uid: "@o5", name: nil, liveFrame: winFrame) == .outOfBounds(ocrRecs[4]))

// 8. Error messages: no auto-set/longPress, no unrelated text in implicit ambiguity, exact-window refusal
let errSet = formatUnsupportedBlindSpotOpError(stepIndex: 1, op: "set", requestedTarget: "Input", blindReason: "window_chrome_only", chromeNodeCount: 3)
precondition(errSet.contains("limited to named click") && errSet.contains("refused auto-set") && errSet.contains("no keystrokes or foreground HID"))
let errLP = formatUnsupportedBlindSpotOpError(stepIndex: 1, op: "longPress", requestedTarget: "Hold", blindReason: "window_chrome_only", chromeNodeCount: 3)
precondition(errLP.contains("refused auto-longPress") && errLP.contains("no click/keystroke attempted"))
let errAmbigImplicit = formatAmbiguousOCRError(stepIndex: 1, op: "click", query: "duplicate", matches: [ocrRecs[2], ocrRecs[3]], includeUid: false)
precondition(!errAmbigImplicit.contains("@o3") && errAmbigImplicit.contains("@(190,295)") && errAmbigImplicit.contains("no click/keystroke attempted"))
let errDup = formatBlindSpotStepError(stepIndex: 2, op: "click", requestedTarget: "Other", blindReason: "window_chrome_only", chromeNodeCount: 3, cause: .duplicateAttemptSuppressed, ocrCount: 0)
precondition(errDup.contains("duplicate capture suppressed") && errDup.contains("no click/keystroke attempted"))
let errCap = formatBlindSpotStepError(stepIndex: 1, op: "click", requestedTarget: "Export", blindReason: "window_chrome_only", chromeNodeCount: 3, cause: .captureUnavailable, ocrCount: 0)
precondition(errCap.contains("no alternative window substituted"))
""",
            ]
        )

        with tempfile.TemporaryDirectory(prefix="fmu-blindspot-swift-") as tmp:
            swift_path = Path(tmp) / "probe.swift"
            bin_path = Path(tmp) / "probe"
            swift_path.write_text(swift, encoding="utf-8")
            subprocess.run(["swiftc", str(swift_path), "-o", str(bin_path)], check=True, timeout=60)
            subprocess.run([str(bin_path)], check=True, timeout=15)


class TestNativeBlindSpotIsolatedMacOSFixtures(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS fixture verification")
    def test_isolated_orders_and_canvas_fixture_end_to_end(self) -> None:
        ax_trusted, sr_permitted = _probe_macos_permissions()
        if not ax_trusted:
            self.skipTest("Accessibility permission not granted in this test session")

        from fmu.guard import BackgroundIntrusionGuard

        with tempfile.TemporaryDirectory(prefix="fmu-blindspot-e2e-") as tmp:
            tmp_path = Path(tmp)
            ax_bin = tmp_path / "fmu-ax"
            canvas_src = tmp_path / "CanvasFixture179.swift"
            canvas_bin = tmp_path / "CanvasFixture179"
            orders_bin = tmp_path / "OrdersFixture179"
            sock_path = str(tmp_path / "fmu-ax.sock")
            stop_file = tmp_path / "stop.json"
            click_log = tmp_path / "clicks.log"
            swap_trigger = tmp_path / "swap.flag"
            close_trigger = tmp_path / "close.flag"
            receipt_file = tmp_path / "receipt.txt"

            canvas_src.write_text(CANVAS_FIXTURE_SWIFT, encoding="utf-8")
            subprocess.run(
                ["swiftc", "-O", str(ROOT / "src" / "fmu" / "native" / "fmu_ax.swift"), "-o", str(ax_bin)],
                check=True,
                timeout=120,
            )
            subprocess.run(["swiftc", str(canvas_src), "-o", str(canvas_bin)], check=True, timeout=60)
            subprocess.run(
                ["swiftc", str(ROOT / "examples" / "cookbook" / "Orders.swift"), "-o", str(orders_bin)],
                check=True,
                timeout=60,
            )

            env = {
                **os.environ,
                "HOME": str(tmp_path / "home"),
                "FMU_HOME": str(tmp_path / "fmu-home"),
                "FMU_LOG_DIR": str(tmp_path / "logs"),
                "FMU_STOP_FILE": str(stop_file),
                "FMU_MENUBAR": "0",
            }
            Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
            Path(env["FMU_HOME"]).mkdir(parents=True, exist_ok=True)
            Path(env["FMU_LOG_DIR"]).mkdir(parents=True, exist_ok=True)

            daemon_proc = subprocess.Popen(
                [str(ax_bin), "--daemon", sock_path],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            canvas_proc = subprocess.Popen(
                [str(canvas_bin), str(click_log), str(swap_trigger), str(close_trigger)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            orders_proc = subprocess.Popen(
                [str(orders_bin), str(receipt_file)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )

            def _event_count() -> int:
                if not click_log.exists():
                    return 0
                return len([ln for ln in click_log.read_text(encoding="utf-8").splitlines() if ln.strip()])

            try:
                for _ in range(100):
                    if Path(sock_path).exists():
                        break
                    time.sleep(0.03)
                self.assertTrue(Path(sock_path).exists(), "Isolated fmu-ax daemon socket did not start")
                ready_line = canvas_proc.stdout.readline().strip() if canvas_proc.stdout else ""
                self.assertTrue(ready_line.startswith("READY "), f"Unexpected canvas ready line: {ready_line}")
                self.assertTrue(orders_proc.stdout and orders_proc.stdout.readline().strip().isdigit())
                time.sleep(0.25)

                with BackgroundIntrusionGuard() as guard:
                    # 1. Healthy AX app (OrdersFixture179): zero # ax_blind, zero [ocr: on ordinary read or miss
                    orders_snap = _send_ax_json(sock_path, {"app": "OrdersFixture179", "diff": False})
                    self.assertIn('app="OrdersFixture179"', orders_snap)
                    self.assertIn("Ticket", orders_snap)
                    self.assertIn("Save", orders_snap)
                    self.assertNotIn("# ax_blind", orders_snap)
                    self.assertNotIn("[ocr:", orders_snap)

                    orders_diff = _send_ax_json(sock_path, {"app": "OrdersFixture179", "diff": True})
                    self.assertIn("= unchanged", orders_diff)
                    self.assertNotIn("# ax_blind", orders_diff)

                    orders_miss = _send_ax_json(
                        sock_path,
                        {"app": "OrdersFixture179", "steps": [{"op": "click", "name": "NoSuchControl"}]},
                    )
                    self.assertIn("target not found (NoSuchControl)", orders_miss)
                    self.assertNotIn("[ocr:", orders_miss)
                    self.assertNotIn("# ocr_recovery", orders_miss)

                    # 2. AX-blind ordinary read: # ax_blind emitted with ZERO OCR capture and ZERO clicks
                    canvas_snap = _send_ax_json(
                        sock_path,
                        {"app": "CanvasFixture179", "window": "CanvasFixture179", "diff": False},
                    )
                    self.assertIn('# ax_blind reason="window_chrome_only"', canvas_snap)
                    self.assertIn("content_els=0", canvas_snap)
                    self.assertNotIn("[ocr:", canvas_snap)
                    self.assertEqual(_event_count(), 0)

                    # 3. Refused auto-set and auto-longPress on AX-blind surface (no click, keystrokes, foreground HID, or OCR)
                    refused_set = _send_ax_json(
                        sock_path,
                        {
                            "app": "CanvasFixture179",
                            "window": "CanvasFixture179",
                            "steps": [{"op": "set", "name": "Export Canvas", "value": "should-not-type"}],
                        },
                    )
                    self.assertIn("limited to named click", refused_set)
                    self.assertIn("refused auto-set", refused_set)
                    self.assertNotIn("[ocr:", refused_set)
                    self.assertEqual(_event_count(), 0)

                    refused_lp = _send_ax_json(
                        sock_path,
                        {
                            "app": "CanvasFixture179",
                            "window": "CanvasFixture179",
                            "steps": [{"op": "longPress", "name": "Export Canvas"}],
                        },
                    )
                    self.assertIn("refused auto-longPress", refused_lp)
                    self.assertNotIn("[ocr:", refused_lp)
                    self.assertEqual(_event_count(), 0)

                    # 4. Disabled OCR (ocr=false): read-only refusal, 0 clicks, 0 OCR capture
                    opt_out = _send_ax_json(
                        sock_path,
                        {
                            "app": "CanvasFixture179",
                            "window": "CanvasFixture179",
                            "ocr": False,
                            "steps": [{"op": "click", "name": "Export Canvas"}],
                        },
                    )
                    self.assertIn("with ocr=false", opt_out)
                    self.assertNotIn("[ocr:", opt_out)
                    self.assertEqual(_event_count(), 0)

                    if sr_permitted:
                        # 5. Substring-only negative: "Save" MUST NOT click "Do Not Save", and unrelated text MUST NOT leak
                        sub_refused = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Save"}],
                            },
                        )
                        self.assertIn("no exact normalized match (substring matches refused)", sub_refused)
                        self.assertNotIn("Unrelated Secret Banner", sub_refused)
                        self.assertNotIn("[ocr:", sub_refused)
                        self.assertEqual(_event_count(), 0)

                        # 6. Ambiguous exact match ("Duplicate" appears twice): refused, 0 clicks, no unrelated text
                        ambig = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Duplicate"}],
                            },
                        )
                        self.assertIn('ambiguous OCR target "duplicate"', ambig)
                        self.assertIn("no click/keystroke attempted", ambig)
                        self.assertNotIn("Unrelated Secret Banner", ambig)
                        self.assertNotIn("[ocr:", ambig)
                        self.assertEqual(_event_count(), 0)

                        # 7. No duplicate recovery attempts in same unmutated batch & no extra capture after failure
                        dup_batch = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [
                                    {"op": "click", "name": "Wrong Target A"},
                                    {"op": "click", "name": "Wrong Target B"},
                                ],
                            },
                        )
                        self.assertIn("no exact normalized match", dup_batch)
                        self.assertIn("duplicate capture suppressed", dup_batch)
                        self.assertNotIn("[ocr:", dup_batch)
                        self.assertEqual(_event_count(), 0)

                        # 8. Positive exact-match named click on isolated canvas: 1 click inside Export Canvas, no unrelated text
                        pos_click = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Export Canvas"}],
                            },
                        )
                        self.assertNotIn("! errors:", pos_click)
                        self.assertIn('# ocr_recovery op=click target="Export Canvas"', pos_click)
                        self.assertIn("source=vision_window_ocr", pos_click)
                        self.assertNotIn("Unrelated Secret Banner", pos_click)
                        self.assertNotIn("[ocr:", pos_click)
                        time.sleep(0.1)
                        lines1 = click_log.read_text(encoding="utf-8").strip().splitlines()
                        self.assertEqual(len(lines1), 1, f"Expected 1 click, got: {lines1}")
                        _, cx1, cy1 = lines1[0].split()
                        self.assertTrue(25.0 <= float(cx1) <= 305.0 and 15.0 <= float(cy1) <= 75.0, f"Click outside Export Canvas: {lines1[0]}")

                        # 9. Same-frame changed content negative:
                        #    Explicit app.ocr() caches "Export Canvas" on this exact PID/windowID/frame;
                        #    then canvas swaps "Export Canvas" -> "Swapped Label" in-place inside the exact same frame.
                        #    Named click("Export Canvas") MUST take a fresh capture and REFUSE to click stale cached coords!
                        explicit_ocr = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "ocr"}],
                            },
                        )
                        self.assertIn('"Export Canvas"', explicit_ocr)

                        swap_trigger.write_text("swap\n", encoding="utf-8")
                        time.sleep(0.2)

                        stale_named = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Export Canvas"}],
                            },
                        )
                        self.assertIn("no exact normalized match", stale_named)
                        self.assertNotIn("Unrelated Secret Banner", stale_named)
                        time.sleep(0.08)
                        self.assertEqual(_event_count(), 1, "Same-frame changed content must not click stale cached label")

                        # Positive click on the newly swapped label succeeds via fresh capture
                        swapped_click = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Swapped Label"}],
                            },
                        )
                        self.assertNotIn("! errors:", swapped_click)
                        self.assertIn('# ocr_recovery op=click target="Swapped Label"', swapped_click)
                        self.assertIn("source=vision_window_ocr", swapped_click)
                        time.sleep(0.1)
                        self.assertEqual(_event_count(), 2)

                        # 10. Explicit @oN UID: valid fresh target succeeds, wrong-window and post-mutation stale rejected
                        ocr_after_swap = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "ocr"}],
                            },
                        )
                        m_uid = re.search(r'@ocr text "Swapped Label" \([^)]+\) \[(@o\d+)\]', ocr_after_swap)
                        self.assertIsNotNone(m_uid, f"Expected Swapped Label UID in:\n{ocr_after_swap}")
                        swapped_uid = m_uid.group(1)

                        # Wrong window (DecoyWindow179 has no OCR snapshot) must refuse @oN
                        wrong_win_uid = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "DecoyWindow179",
                                "steps": [{"op": "click", "uid": swapped_uid}],
                            },
                        )
                        self.assertIn("stale OCR target", wrong_win_uid)
                        self.assertIn("no_ocr_snapshot", wrong_win_uid)
                        self.assertEqual(_event_count(), 2)

                        # Valid fresh explicit @oN on CanvasFixture179 succeeds
                        uid_click = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "click", "uid": swapped_uid}],
                            },
                        )
                        self.assertNotIn("! errors:", uid_click)
                        time.sleep(0.1)
                        self.assertEqual(_event_count(), 3)

                        # Repeat @oN after mutation without fresh app.ocr() is rejected as stale
                        stale_uid = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "window": "CanvasFixture179",
                                "steps": [{"op": "click", "uid": swapped_uid}],
                            },
                        )
                        self.assertIn("mutated_since_ocr", stale_uid)
                        self.assertEqual(_event_count(), 3)

                    # 11. Missing target window must NOT substitute sibling DecoyWindow179 (same PID!)
                    close_trigger.write_text("close\n", encoding="utf-8")
                    time.sleep(0.2)
                    missing_win_out = _send_ax_json(
                        sock_path,
                        {
                            "app": "CanvasFixture179",
                            "window": "CanvasFixture179",
                            "steps": [{"op": "click", "name": "Export Canvas"}],
                        },
                    )
                    self.assertTrue(
                        ("not found" in missing_win_out.lower()) or ("capture unavailable" in missing_win_out.lower()),
                        f"Expected missing window refusal, got:\n{missing_win_out}",
                    )
                    self.assertNotIn("# ocr_recovery", missing_win_out)
                    time.sleep(0.08)
                    expected_before_stop = 3 if sr_permitted else 0
                    self.assertEqual(_event_count(), expected_before_stop, "Missing window must never click sibling DecoyWindow179")

                    # 12. Parallel safety: concurrent reads on OrdersFixture179 + DecoyWindow179
                    par_results: dict[str, str] = {}

                    def _worker(key: str, payload: dict[str, object]) -> None:
                        par_results[key] = _send_ax_json(sock_path, payload)

                    t1 = threading.Thread(
                        target=_worker,
                        args=("orders", {"app": "OrdersFixture179", "agent": "par-1", "diff": False}),
                    )
                    t2 = threading.Thread(
                        target=_worker,
                        args=("decoy", {"app": "CanvasFixture179", "window": "DecoyWindow179", "agent": "par-2", "diff": False}),
                    )
                    t1.start()
                    t2.start()
                    t1.join(timeout=10)
                    t2.join(timeout=10)
                    self.assertIn('agent="par-1"', par_results["orders"])
                    self.assertNotIn("# ax_blind", par_results["orders"])
                    self.assertIn('agent="par-2"', par_results["decoy"])
                    self.assertIn('# ax_blind reason="window_chrome_only"', par_results["decoy"])

                    # 13. Stop safety: isolated stop file blocks further action immediately
                    stop_file.write_text('{"stopped": true}\n', encoding="utf-8")
                    stopped_out = _send_ax_json(
                        sock_path,
                        {
                            "app": "CanvasFixture179",
                            "window": "DecoyWindow179",
                            "steps": [{"op": "click", "name": "Decoy Target"}],
                        },
                    )
                    self.assertIn("[USER_STOPPED]", stopped_out)
                    stop_file.unlink(missing_ok=True)
                    self.assertEqual(_event_count(), expected_before_stop)

                rep = guard.stop()
                self.assertTrue(
                    rep.passed_background_invariant,
                    f"Background focus/cursor invariant violated: {rep}",
                )
            finally:
                for proc in (orders_proc, canvas_proc, daemon_proc):
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()


if __name__ == "__main__":
    unittest.main()
