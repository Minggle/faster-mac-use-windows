# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Regression tests for optimized native macOS AX blind-spot recovery, exact-window capture, and safety guards."""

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
    var mode = "main"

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
        if mode == "decoy" {
            items = [
                ("Decoy Target", NSRect(x: 36, y: 36, width: 240, height: 40)),
                ("Export Canvas", NSRect(x: 36, y: 112, width: 240, height: 40)),
            ]
        } else if mode == "shared1" {
            items = [
                ("Alpha Target", NSRect(x: 36, y: 36, width: 240, height: 40)),
                ("Shared Common", NSRect(x: 36, y: 112, width: 240, height: 40)),
            ]
        } else if mode == "shared2" {
            items = [
                ("Beta Target", NSRect(x: 36, y: 36, width: 240, height: 40)),
                ("Shared Common", NSRect(x: 36, y: 112, width: 240, height: 40)),
            ]
        } else {
            let primaryLabel = swapped ? "Swapped Label" : "Export Canvas"
            items = [
                (primaryLabel, NSRect(x: 32, y: 20, width: 230, height: 38)),
                ("确认导出", NSRect(x: 280, y: 20, width: 150, height: 38)),
                ("Do Not Save", NSRect(x: 32, y: 80, width: 200, height: 38)),
                ("不要保存", NSRect(x: 280, y: 80, width: 150, height: 38)),
                ("Duplicate", NSRect(x: 32, y: 142, width: 150, height: 38)),
                ("Duplicate", NSRect(x: 240, y: 142, width: 150, height: 38)),
                ("Unrelated Secret Banner", NSRect(x: 32, y: 212, width: 340, height: 38)),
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
let moveTriggerURL = args.count > 3 ? URL(fileURLWithPath: args[3]) : nil
let closeTriggerURL = args.count > 4 ? URL(fileURLWithPath: args[4]) : nil
let app = NSApplication.shared
app.setActivationPolicy(.accessory)

func makeWindow(title: String, rect: NSRect, mode: String) -> (NSWindow, CanvasView) {
    let w = NSWindow(
        contentRect: rect,
        styleMask: [.titled, .closable, .miniaturizable, .resizable],
        backing: .buffered,
        defer: false
    )
    w.title = title
    let v = CanvasView(frame: w.contentView!.bounds)
    v.mode = mode
    v.autoresizingMask = [.width, .height]
    w.contentView = v
    w.orderBack(nil)
    return (w, v)
}

let (win, view) = makeWindow(title: "FmuCanvasFixture", rect: NSRect(x: 160, y: 180, width: 460, height: 290), mode: "main")
let (decoyWin, _) = makeWindow(title: "FmuDecoyWindow", rect: NSRect(x: 640, y: 180, width: 340, height: 210), mode: "decoy")
let (sharedWin1, _) = makeWindow(title: "FmuSharedCanvas", rect: NSRect(x: 160, y: 500, width: 340, height: 200), mode: "shared1")
let (sharedWin2, _) = makeWindow(title: "FmuSharedCanvas", rect: NSRect(x: 540, y: 500, width: 340, height: 200), mode: "shared2")
let trackedWindows: [(String, NSWindow)] = [
    ("main", win),
    ("decoy", decoyWin),
    ("shared1", sharedWin1),
    ("shared2", sharedWin2),
]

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
    var matchedTag = "other"
    var relX = pt.x
    var relY = pt.y
    for (tag, w) in trackedWindows where w.isVisible {
        let cr = w.contentRect(forFrameRect: w.frame)
        if cr.contains(pt) {
            matchedTag = tag
            relX = pt.x - cr.origin.x
            relY = (cr.origin.y + cr.height) - pt.y
            break
        }
    }
    appendLog(String(format: "click %@ %.1f %.1f\n", matchedTag, relX, relY))
    return ev
}
NSEvent.addLocalMonitorForEvents(matching: .keyDown) { ev in
    appendLog("key \(ev.characters ?? "")\n")
    return ev
}

var movedOnce = false
let timer = Timer.scheduledTimer(withTimeInterval: 0.03, repeats: true) { _ in
    if let swapURL = swapTriggerURL, FileManager.default.fileExists(atPath: swapURL.path), !view.swapped {
        view.swapped = true
        view.needsDisplay = true
        view.displayIfNeeded()
    }
    if let moveURL = moveTriggerURL, FileManager.default.fileExists(atPath: moveURL.path), !movedOnce {
        movedOnce = true
        var f = win.frame
        f.origin.x += 60
        f.origin.y += 40
        win.setFrame(f, display: true)
    }
    if let closeURL = closeTriggerURL, FileManager.default.fileExists(atPath: closeURL.path), win.isVisible {
        win.orderOut(nil)
    }
}
RunLoop.main.add(timer, forMode: .common)

DispatchQueue.main.async {
    print("READY \(ProcessInfo.processInfo.processIdentifier) \(win.windowNumber) \(decoyWin.windowNumber) \(sharedWin1.windowNumber) \(sharedWin2.windowNumber)")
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
    def test_no_permission_prompts_no_hint_preflight_and_stop_checkpoints(self) -> None:
        swift_src = (ROOT / "src" / "fmu" / "native" / "fmu_ax.swift").read_text(encoding="utf-8")
        self.assertNotIn("CGRequestScreenCaptureAccess", swift_src)
        exec_idx = swift_src.index("func executeRequest(_ req: BatchRequest)")
        trust_idx = swift_src.index("if !AXIsProcessTrusted()", exec_idx)
        find_idx = swift_src.index("guard var app = findApp(", exec_idx)
        self.assertLess(trust_idx, find_idx)

        # Ensure read-only # ax_blind formatting does NOT unconditionally invoke CGPreflightScreenCaptureAccess()
        final_blind_idx = swift_src.index("formatAXBlindNotice(", trust_idx)
        final_blind_end = swift_src.index("if !stepErrors.isEmpty", final_blind_idx)
        final_blind_block = swift_src[final_blind_idx:final_blind_end]
        self.assertIn("screenRecordingPermitted: probedScreenRecording", final_blind_block)
        self.assertNotIn("CGPreflightScreenCaptureAccess()", final_blind_block)

        # Ensure stop is checked BOTH before capture AND after capture before dispatch
        blind_branch_start = swift_src.index("else if case .axBlind(", trust_idx)
        rec_start = swift_src.index("let freshExactApp = TargetApp(", blind_branch_start)
        rec_match_start = swift_src.index("switch matchOCRTargetSafely(", rec_start)
        before_cap = swift_src[blind_branch_start:rec_start]
        after_cap = swift_src[rec_start:rec_match_start]
        self.assertIn("MenuBarController.shared.checkStopped()", before_cap)
        self.assertIn("MenuBarController.shared.checkStopped()", after_cap)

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

    def test_permission_denials_and_ocr_value_via_mock_fixtures(self) -> None:
        """Deterministic fixture test for denied Accessibility & Screen Recording without modifying host TCC."""
        from fmu.cua_runtime import AppHandle

        class _DeniedSRMac:
            def execute(self, req: dict[str, object]) -> str:
                return (
                    '# app="CanvasApp" pid=1 win="CanvasApp" els=3 crc=12345678 obs=1 ms=4.2\n'
                    '# ax_blind reason="window_chrome_only" content_els=0 chrome_els=3 screen_recording=denied hint="grant Screen Recording"\n'
                    '[ocr: 0 pixel text blocks, source=AX fallback (partial), labels=1. Screen Recording denied]\n'
                    '@ax-text "Close" (20,20)\n'
                    "= unchanged"
                )

        class _DeniedAXMac:
            def execute(self, req: dict[str, object]) -> str:
                return (
                    "Error: macOS Accessibility permission not granted (AXIsProcessTrusted=false) "
                    "for fmu-ax (pid=123); grant Accessibility to the host app"
                )

        class _RtSR:
            mac = _DeniedSRMac()

        class _RtAX:
            mac = _DeniedAXMac()

        app_sr = AppHandle(_RtSR(), "CanvasApp", defer_init=True)
        out_sr = app_sr.ocrValue()
        self.assertIn('# ax_blind reason="window_chrome_only"', out_sr)
        self.assertIn("screen_recording=denied", out_sr)
        self.assertIn("source=AX fallback (partial)", out_sr)
        self.assertIn('@ax-text "Close" (20,20)', out_sr)
        self.assertNotIn("= unchanged", out_sr)

        app_ax = AppHandle(_RtAX(), "CanvasApp", defer_init=True)
        out_ax = app_ax.snapshot()
        self.assertIn("AXIsProcessTrusted=false", out_ax)
        self.assertNotIn("# ax_blind", out_ax)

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
    def test_swift_en_zh_matching_scale_origins_permissions_and_stop_simulation(self) -> None:
        """Deterministic Swift unit & simulation tests (EN/ZH exact matching, 1x/2x + nonzero/negative origins,
        mid-OCR window move/disappearance, denied permissions, and post-capture pre-dispatch stop gate)."""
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

// 3. Electron / custom canvas classification + healthy negatives
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .axBlind(reason: "window_chrome_only", chromeNodeCount: 4, contentNodeCount: 0)
)
precondition(
    classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .axBlind(reason: "empty_ax_tree", chromeNodeCount: 0, contentNodeCount: 0)
)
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

// 4. 1x/2x scale-invariant Vision normalized bbox mapping on zero, nonzero, and negative multi-monitor origins
let normBox = CGRect(x: 0.25, y: 0.70, width: 0.20, height: 0.10) // midX=0.35, midY=0.75 -> top-down y=0.25
// 1x/2x display-point equivalence: winFrame is in points regardless of 1x (400x300px) vs 2x (800x600px) image
let mapZero = mapVisionBoxToWindowRect(bbox: normBox, winFrame: CGRect(x: 0, y: 0, width: 400, height: 300))
precondition(mapZero.cx == 140 && mapZero.cy == 75 && mapZero.w == 80 && mapZero.h == 30)
let mapNonZero = mapVisionBoxToWindowRect(bbox: normBox, winFrame: CGRect(x: 320, y: 180, width: 460, height: 300))
precondition(mapNonZero.cx == 481 && mapNonZero.cy == 255 && mapNonZero.w == 92 && mapNonZero.h == 30)
let negFrame = CGRect(x: -1440, y: -120, width: 460, height: 300)
let mapNeg = mapVisionBoxToWindowRect(bbox: normBox, winFrame: negFrame)
precondition(mapNeg.cx == -1279 && mapNeg.cy == -45 && mapNeg.w == 92 && mapNeg.h == 30)
precondition(negFrame.contains(CGPoint(x: mapNeg.cx, y: mapNeg.cy)))

// 5. English & Chinese exact normalized matching + substring & duplicate negatives
precondition(containsNonASCII("确认导出"))
precondition(!containsNonASCII("Export Canvas"))
precondition(normalizeOCRLabel("  导出\u{3000}画布  ") == "导出 画布")
let ocrRecs = [
    NodeRecord(uid: "@o1", structKey: "o1", role: "ocr", label: "Export   Canvas", value: "", enabled: true, x: 140, y: 160, w: 160, h: 30),
    NodeRecord(uid: "@o2", structKey: "o2", role: "ocr", label: "Do Not Save", value: "", enabled: true, x: 140, y: 220, w: 160, h: 30),
    NodeRecord(uid: "@o3", structKey: "o3", role: "ocr", label: "确认导出", value: "", enabled: true, x: 400, y: 160, w: 120, h: 30),
    NodeRecord(uid: "@o4", structKey: "o4", role: "ocr", label: "不要保存", value: "", enabled: true, x: 400, y: 220, w: 120, h: 30),
    NodeRecord(uid: "@o5", structKey: "o5", role: "ocr", label: "Duplicate", value: "", enabled: true, x: 140, y: 280, w: 100, h: 30),
    NodeRecord(uid: "@o6", structKey: "o6", role: "ocr", label: "Duplicate", value: "", enabled: true, x: 340, y: 280, w: 100, h: 30),
    NodeRecord(uid: "@o7", structKey: "o7", role: "ocr", label: "确认", value: "", enabled: true, x: 140, y: 340, w: 80, h: 30),
    NodeRecord(uid: "@o8", structKey: "o8", role: "ocr", label: "确认", value: "", enabled: true, x: 340, y: 340, w: 80, h: 30),
    NodeRecord(uid: "@o9", structKey: "o9", role: "ocr", label: "Offscreen", value: "", enabled: true, x: 1400, y: 900, w: 90, h: 30),
]
// Substring-only negatives (EN + ZH) MUST fail
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Save", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Export", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "保存", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "导出", liveFrame: winFrame) == .notFound)
// Exact normalized positives (EN + ZH)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "  export canvas ", liveFrame: winFrame) == .matched(ocrRecs[0]))
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: " 确认导出 ", liveFrame: winFrame) == .matched(ocrRecs[2]))
// Ambiguous duplicates (EN + ZH)
if case .ambiguous(_, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Duplicate", liveFrame: winFrame) {
    precondition(m.count == 2)
} else { preconditionFailure("Expected ambiguous EN") }
if case .ambiguous(_, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "确认", liveFrame: winFrame) {
    precondition(m.count == 2)
} else { preconditionFailure("Expected ambiguous ZH") }
precondition(matchOCRTargetSafely(records: ocrRecs, uid: "@o9", name: nil, liveFrame: winFrame) == .outOfBounds(ocrRecs[8]))

// 6. Mid-OCR target disappearance / move simulation via verifyLiveWindowBeforeDispatch
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: 101,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: winFrame, clickPoint: CGPoint(x: 200, y: 200)
    ) == nil
)
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: kCGNullWindowID,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: .zero, clickPoint: CGPoint(x: 200, y: 200)
    ) == "window_identity_changed"
)
let movedDuringOCR = CGRect(x: 160, y: 100, width: 800, height: 600)
precondition(
    verifyLiveWindowBeforeDispatch(
        processAlive: true, capturedWindowID: 101, liveWindowID: 101,
        expectedTitle: "Canvas", liveTitle: "Canvas",
        capturedFrame: winFrame, liveFrame: movedDuringOCR, clickPoint: CGPoint(x: 200, y: 200)
    ) == "window_frame_changed"
)

// 7. Read-only # ax_blind formatting: not_checked + concise hint on first read, compact on warm repeat
let firstNotice = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: nil, includeHint: true)
precondition(firstNotice.contains("screen_recording=not_checked") && firstNotice.contains("hint=\""))
let warmNotice = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: nil, includeHint: false)
precondition(warmNotice == "# ax_blind reason=\"window_chrome_only\" content_els=0 chrome_els=3 screen_recording=not_checked")
let deniedNotice = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: false, includeHint: true)
precondition(deniedNotice.contains("screen_recording=denied") && deniedNotice.contains("no prompt"))

// 8. Deterministic post-capture / pre-dispatch user Stop simulation using isolated stop file
let tmpStop = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("fmu-sim-stop-\(UUID().uuidString).json")
defer { try? FileManager.default.removeItem(at: tmpStop) }
var dispatched = 0
func simulateRecoveryDispatch(stopFile: URL, triggerStopAfterCapture: Bool) -> String {
    if FileManager.default.fileExists(atPath: stopFile.path) { return "USER_STOPPED_BEFORE_CAPTURE" }
    // Capture phase completes here
    if triggerStopAfterCapture {
        try? "{\"stopped\":true}\n".write(to: stopFile, atomically: true, encoding: .utf8)
    }
    if FileManager.default.fileExists(atPath: stopFile.path) { return "USER_STOPPED_AFTER_CAPTURE" }
    dispatched += 1
    return "DISPATCHED"
}
precondition(simulateRecoveryDispatch(stopFile: tmpStop, triggerStopAfterCapture: true) == "USER_STOPPED_AFTER_CAPTURE")
precondition(dispatched == 0, "Stop triggered after capture must block dispatch with 0 clicks")
precondition(simulateRecoveryDispatch(stopFile: tmpStop, triggerStopAfterCapture: false) == "USER_STOPPED_BEFORE_CAPTURE")
precondition(dispatched == 0, "Stop present before capture must block capture and dispatch")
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
    def test_isolated_en_zh_multiwindow_and_safety_fixtures_end_to_end(self) -> None:
        if os.environ.get("CI") and not os.environ.get("FMU_RUN_LIVE_MACOS_FIXTURES"):
            self.skipTest("Live macOS GUI fixture skipped on untrusted CI (set FMU_RUN_LIVE_MACOS_FIXTURES=1 locally)")
        ax_trusted, sr_permitted = _probe_macos_permissions()
        if not ax_trusted:
            self.skipTest("Accessibility permission not granted in this test session")

        from fmu.guard import BackgroundIntrusionGuard

        with tempfile.TemporaryDirectory(prefix="fmu-blindspot-e2e-") as tmp:
            tmp_path = Path(tmp)
            ax_bin = tmp_path / "fmu-ax"
            canvas_src = tmp_path / "FmuCanvasFixture.swift"
            canvas_bin = tmp_path / "FmuCanvasFixture"
            orders_bin = tmp_path / "FmuOrdersFixture"
            sock_path = str(tmp_path / "fmu-ax.sock")
            stop_file = tmp_path / "stop.json"
            click_log = tmp_path / "clicks.log"
            swap_trigger = tmp_path / "swap.flag"
            move_trigger = tmp_path / "move.flag"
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
                [str(canvas_bin), str(click_log), str(swap_trigger), str(move_trigger), str(close_trigger)],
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

            def _events() -> list[str]:
                if not click_log.exists():
                    return []
                return [ln.strip() for ln in click_log.read_text(encoding="utf-8").splitlines() if ln.strip()]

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
                    # 1. Healthy AX app (FmuOrdersFixture): zero # ax_blind, zero [ocr:
                    orders_snap = _send_ax_json(sock_path, {"app": "FmuOrdersFixture", "diff": False})
                    self.assertIn("Ticket", orders_snap)
                    self.assertNotIn("# ax_blind", orders_snap)
                    self.assertNotIn("[ocr:", orders_snap)

                    orders_diff = _send_ax_json(sock_path, {"app": "FmuOrdersFixture", "diff": True})
                    self.assertIn("= unchanged", orders_diff)
                    self.assertNotIn("# ax_blind", orders_diff)

                    # 2. Read-only chrome-only canvas: first read has screen_recording=not_checked + concise hint;
                    #    second read omits repeated hint (compact warm read), ZERO OCR capture!
                    c_snap1 = _send_ax_json(
                        sock_path,
                        {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "diff": False},
                    )
                    self.assertIn('# ax_blind reason="window_chrome_only"', c_snap1)
                    self.assertIn("screen_recording=not_checked", c_snap1)
                    self.assertIn('hint="', c_snap1)
                    self.assertNotIn("[ocr:", c_snap1)

                    c_snap2 = _send_ax_json(
                        sock_path,
                        {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "diff": False},
                    )
                    self.assertIn('# ax_blind reason="window_chrome_only"', c_snap2)
                    self.assertIn("screen_recording=not_checked", c_snap2)
                    self.assertNotIn('hint="', c_snap2)
                    self.assertNotIn("[ocr:", c_snap2)
                    self.assertEqual(len(_events()), 0)

                    # 3. Refused auto-set, auto-longPress, and ocr=false
                    ref_set = _send_ax_json(
                        sock_path,
                        {
                            "app": "FmuCanvasFixture",
                            "window": "FmuCanvasFixture",
                            "steps": [{"op": "set", "name": "Export Canvas", "value": "x"}],
                        },
                    )
                    self.assertIn("refused auto-set", ref_set)
                    ref_lp = _send_ax_json(
                        sock_path,
                        {
                            "app": "FmuCanvasFixture",
                            "window": "FmuCanvasFixture",
                            "steps": [{"op": "longPress", "name": "Export Canvas"}],
                        },
                    )
                    self.assertIn("refused auto-longPress", ref_lp)
                    ref_off = _send_ax_json(
                        sock_path,
                        {
                            "app": "FmuCanvasFixture",
                            "window": "FmuCanvasFixture",
                            "ocr": False,
                            "steps": [{"op": "click", "name": "Export Canvas"}],
                        },
                    )
                    self.assertIn("with ocr=false", ref_off)
                    self.assertEqual(len(_events()), 0)

                    expected_clicks = 0
                    if sr_permitted:
                        # 4. English & Chinese substring negatives + unrelated text non-leak
                        en_sub = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [{"op": "click", "name": "Save"}],
                            },
                        )
                        self.assertIn("no exact normalized match (substring matches refused)", en_sub)
                        self.assertNotIn("Unrelated Secret Banner", en_sub)
                        self.assertNotIn("[ocr:", en_sub)

                        zh_sub = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [{"op": "click", "name": "保存"}],
                            },
                        )
                        self.assertIn("no exact normalized match (substring matches refused)", zh_sub)
                        self.assertNotIn("Unrelated Secret Banner", zh_sub)
                        self.assertNotIn("[ocr:", zh_sub)

                        # Ambiguous duplicate refused
                        ambig = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [{"op": "click", "name": "Duplicate"}],
                            },
                        )
                        self.assertIn('ambiguous OCR target "duplicate"', ambig)
                        self.assertNotIn("Unrelated Secret Banner", ambig)
                        self.assertEqual(len(_events()), 0)

                        # 5. Duplicate capture suppression in same unmutated batch
                        dup_batch = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [
                                    {"op": "click", "name": "Missing A"},
                                    {"op": "click", "name": "Missing B"},
                                ],
                            },
                        )
                        self.assertIn("duplicate capture suppressed", dup_batch)
                        self.assertNotIn("[ocr:", dup_batch)
                        self.assertEqual(len(_events()), 0)

                        # 6. Positive English exact click ("Export Canvas") on nonzero-origin window
                        en_pos = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [{"op": "click", "name": "Export Canvas"}],
                            },
                        )
                        self.assertNotIn("! errors:", en_pos)
                        self.assertIn('# ocr_recovery op=click target="Export Canvas"', en_pos)
                        self.assertNotIn("Unrelated Secret Banner", en_pos)
                        time.sleep(0.1)
                        expected_clicks += 1
                        evs = _events()
                        self.assertEqual(len(evs), expected_clicks)
                        _, tag1, x1, y1 = evs[-1].split()
                        self.assertEqual(tag1, "main")
                        self.assertTrue(20.0 <= float(x1) <= 270.0 and 10.0 <= float(y1) <= 68.0, f"Bad EN hit: {evs[-1]}")

                        # 7. Positive Chinese exact click ("确认导出") via .accurate Vision OCR
                        zh_pos = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [{"op": "click", "name": "确认导出"}],
                            },
                        )
                        self.assertNotIn("! errors:", zh_pos)
                        self.assertIn('# ocr_recovery op=click target="确认导出"', zh_pos)
                        self.assertNotIn("Unrelated Secret Banner", zh_pos)
                        time.sleep(0.1)
                        expected_clicks += 1
                        evs = _events()
                        self.assertEqual(len(evs), expected_clicks)
                        _, tag2, x2, y2 = evs[-1].split()
                        self.assertEqual(tag2, "main")
                        self.assertTrue(265.0 <= float(x2) <= 440.0 and 10.0 <= float(y2) <= 68.0, f"Bad ZH hit: {evs[-1]}")

                        # 8. Same-title multi-window isolation (two windows both titled "FmuSharedCanvas")
                        #    Locate which windowIndex corresponds to Alpha Target vs Beta Target
                        shared_indices: dict[str, int] = {}
                        for idx in range(1, 5):
                            probe = _send_ax_json(
                                sock_path,
                                {"app": "FmuCanvasFixture", "windowIndex": idx, "diff": False},
                            )
                            if 'win="FmuSharedCanvas"' in probe:
                                ocr_w = _send_ax_json(
                                    sock_path,
                                    {"app": "FmuCanvasFixture", "windowIndex": idx, "steps": [{"op": "ocr"}]},
                                )
                                if "Alpha Target" in ocr_w:
                                    shared_indices["alpha"] = idx
                                elif "Beta Target" in ocr_w:
                                    shared_indices["beta"] = idx
                        self.assertEqual(set(shared_indices.keys()), {"alpha", "beta"}, f"Did not find both same-title windows: {shared_indices}")
                        # Calling click("Alpha Target") against the Beta same-title window MUST NOT hit Alpha window!
                        cross_miss = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "windowIndex": shared_indices["beta"],
                                "steps": [{"op": "click", "name": "Alpha Target"}],
                            },
                        )
                        self.assertIn("no exact normalized match", cross_miss)
                        self.assertEqual(len(_events()), expected_clicks)
                        # Calling click("Beta Target") on Beta window hits shared2 strictly
                        beta_hit = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "windowIndex": shared_indices["beta"],
                                "steps": [{"op": "click", "name": "Beta Target"}],
                            },
                        )
                        self.assertNotIn("! errors:", beta_hit)
                        time.sleep(0.1)
                        expected_clicks += 1
                        evs = _events()
                        self.assertEqual(len(evs), expected_clicks)
                        self.assertTrue(evs[-1].startswith("click shared2 "), f"Expected shared2 click, got: {evs[-1]}")

                        # 9. Same-frame redraw negative: cache Export Canvas via ocr(), swap in-place, click("Export Canvas") -> 0 clicks!
                        _send_ax_json(
                            sock_path,
                            {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "ocr"}]},
                        )
                        swap_trigger.write_text("swap\n", encoding="utf-8")
                        time.sleep(0.2)
                        stale_after_swap = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [{"op": "click", "name": "Export Canvas"}],
                            },
                        )
                        self.assertIn("no exact normalized match", stale_after_swap)
                        self.assertEqual(len(_events()), expected_clicks)

                        # 10. Window move invalidates explicit @oN cache (window_frame_changed) -> 0 clicks!
                        ocr_before_move = _send_ax_json(
                            sock_path,
                            {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "ocr"}]},
                        )
                        m_uid = re.search(r'@ocr text "Swapped Label" \([^)]+\) \[(@o\d+)\]', ocr_before_move)
                        self.assertIsNotNone(m_uid, f"Expected Swapped Label UID in:\n{ocr_before_move}")
                        swapped_uid = m_uid.group(1)
                        move_trigger.write_text("move\n", encoding="utf-8")
                        time.sleep(0.2)
                        moved_uid_click = _send_ax_json(
                            sock_path,
                            {
                                "app": "FmuCanvasFixture",
                                "window": "FmuCanvasFixture",
                                "steps": [{"op": "click", "uid": swapped_uid}],
                            },
                        )
                        self.assertIn("window_frame_changed", moved_uid_click)
                        self.assertEqual(len(_events()), expected_clicks)

                    # 11. Target disappearance: close main window while sibling FmuDecoyWindow has "Export Canvas"
                    close_trigger.write_text("close\n", encoding="utf-8")
                    time.sleep(0.2)
                    missing_win = _send_ax_json(
                        sock_path,
                        {
                            "app": "FmuCanvasFixture",
                            "window": "FmuCanvasFixture",
                            "steps": [{"op": "click", "name": "Export Canvas"}],
                        },
                    )
                    self.assertNotIn("# ocr_recovery", missing_win)
                    self.assertEqual(len(_events()), expected_clicks)

                    # 12. User stop before capture via isolated stop file -> immediate [USER_STOPPED], 0 clicks
                    stop_file.write_text('{"stopped": true}\n', encoding="utf-8")
                    stopped = _send_ax_json(
                        sock_path,
                        {
                            "app": "FmuCanvasFixture",
                            "window": "FmuDecoyWindow",
                            "steps": [{"op": "click", "name": "Decoy Target"}],
                        },
                    )
                    self.assertIn("[USER_STOPPED]", stopped)
                    stop_file.unlink(missing_ok=True)
                    self.assertEqual(len(_events()), expected_clicks)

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
