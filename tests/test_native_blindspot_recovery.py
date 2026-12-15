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
        } else if mode == "mixed_blind" {
            items = [
                ("Export", NSRect(x: 36, y: 36, width: 220, height: 40)),
                ("Blind Only", NSRect(x: 36, y: 112, width: 220, height: 40)),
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

final class ButtonHandler: NSObject {
    let logFn: (String) -> Void
    init(_ logFn: @escaping (String) -> Void) {
        self.logFn = logFn
    }
    @objc func onExport(_ sender: Any?) {
        logFn("ax_btn mixed_healthy Export\n")
    }
}

let args = CommandLine.arguments
let clickLogURL = URL(fileURLWithPath: args[1])
let swapTriggerURL = args.count > 2 ? URL(fileURLWithPath: args[2]) : nil
let moveTriggerURL = args.count > 3 ? URL(fileURLWithPath: args[3]) : nil
let closeTriggerURL = args.count > 4 ? URL(fileURLWithPath: args[4]) : nil
let app = NSApplication.shared
app.setActivationPolicy(.accessory)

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

let btnHandler = ButtonHandler(appendLog)

func makeCanvasWindow(title: String, rect: NSRect, mode: String) -> (NSWindow, CanvasView) {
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

func makeHealthyMixedWindow(title: String, rect: NSRect) -> NSWindow {
    let w = NSWindow(
        contentRect: rect,
        styleMask: [.titled, .closable, .miniaturizable, .resizable],
        backing: .buffered,
        defer: false
    )
    w.title = title
    let rootView = NSView(frame: w.contentView!.bounds)
    rootView.autoresizingMask = [.width, .height]
    let btn = NSButton(title: "Export", target: btnHandler, action: #selector(ButtonHandler.onExport(_:)))
    btn.frame = NSRect(x: 40, y: 80, width: 120, height: 32)
    rootView.addSubview(btn)
    w.contentView = rootView
    w.orderBack(nil)
    return w
}

let (win, view) = makeCanvasWindow(title: "FmuCanvasFixture", rect: NSRect(x: 100, y: 180, width: 460, height: 290), mode: "main")
let (decoyWin, _) = makeCanvasWindow(title: "FmuDecoyWindow", rect: NSRect(x: 580, y: 180, width: 320, height: 210), mode: "decoy")
let (sharedWin1, _) = makeCanvasWindow(title: "FmuSharedCanvas", rect: NSRect(x: 100, y: 500, width: 320, height: 200), mode: "shared1")
let (sharedWin2, _) = makeCanvasWindow(title: "FmuSharedCanvas", rect: NSRect(x: 450, y: 500, width: 320, height: 200), mode: "shared2")
let mixedHealthyWin = makeHealthyMixedWindow(title: "FmuMixedTitle", rect: NSRect(x: 800, y: 500, width: 300, height: 200))
let (mixedBlindWin, _) = makeCanvasWindow(title: "FmuMixedTitle", rect: NSRect(x: 920, y: 180, width: 300, height: 200), mode: "mixed_blind")

let trackedWindows: [(String, NSWindow)] = [
    ("main", win),
    ("decoy", decoyWin),
    ("shared1", sharedWin1),
    ("shared2", sharedWin2),
    ("mixed_healthy", mixedHealthyWin),
    ("mixed_blind", mixedBlindWin),
]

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
    print("READY \(ProcessInfo.processInfo.processIdentifier) \(win.windowNumber) \(decoyWin.windowNumber) \(sharedWin1.windowNumber) \(sharedWin2.windowNumber) \(mixedHealthyWin.windowNumber) \(mixedBlindWin.windowNumber)")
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
    def test_no_permission_prompts_no_hint_preflight_and_b1_b6_guards(self) -> None:
        swift_src = (ROOT / "src" / "fmu" / "native" / "fmu_ax.swift").read_text(encoding="utf-8")
        exec_idx = swift_src.index("func executeRequest(_ req: BatchRequest)")
        # Explicit opt-in CGRequestScreenCaptureAccess may only exist inside handleControlRequest under requestScreenCapture == true
        ctrl_idx = swift_src.index("func handleControlRequest(_ req: BatchRequest)")
        before_ctrl = swift_src[:ctrl_idx]
        ctrl_body = swift_src[ctrl_idx:exec_idx]
        exec_after = swift_src[exec_idx:]
        self.assertNotIn("CGRequestScreenCaptureAccess", before_ctrl)
        self.assertNotIn("CGRequestScreenCaptureAccess", exec_after)
        self.assertEqual(ctrl_body.count("CGRequestScreenCaptureAccess"), 1)
        self.assertIn("if req.requestScreenCapture == true", ctrl_body)
        trust_idx = swift_src.index("if !AXIsProcessTrusted()", exec_idx)
        find_idx = swift_src.index("guard var app = findApp(", exec_idx)
        self.assertLess(trust_idx, find_idx)

        # B1: Per-window identity uses PID + real windowID across AX cache/baselines/pruned/OCR
        self.assertIn("makeWindowIdentityKey(", swift_src[trust_idx:])
        self.assertIn("state.purgeAppPid(", swift_src[trust_idx:])
        self.assertIn("canPersistWindowState", swift_src[trust_idx:])

        # B2: Exact-window capture + WindowCapture provenance across capture/screenshot/OCR
        cap_start = swift_src.index("func captureAppWindowCGImage(")
        cap_end = swift_src.index("func saveAppWindowScreenshot(", cap_start)
        cap_body = swift_src[cap_start:cap_end]
        self.assertIn("selectCaptureWindowCandidate(", cap_body)
        self.assertIn("MenuBarController.shared.checkStopped()", cap_body)
        self.assertIn("interruptibleSleep(ms: 120)", cap_body)
        self.assertNotIn("usleep(120_000)", cap_body)

        shot_start = cap_end
        shot_end = swift_src.index("func axTextFallback(", shot_start)
        shot_body = swift_src[shot_start:shot_end]
        self.assertIn("canReuseCachedCapture(", shot_body)
        self.assertIn("requireExactWindow: requireExactWindow", shot_body)

        ocr_start = swift_src.index("func performWindowOCRDetailed(")
        ocr_end = swift_src.index("func performWindowOCR(", ocr_start)
        ocr_body = swift_src[ocr_start:ocr_end]
        self.assertIn("canReuseCachedCapture(", ocr_body)
        self.assertIn("capturedWinID = pre.windowID", ocr_body)

        # B3: Positive mutation tracking (only dispatched inputs mutate; no stepRefusedAction)
        exec_body = swift_src[exec_idx:]
        self.assertIn("var stepDispatchedMutation = false", exec_body)
        self.assertNotIn("stepRefusedAction", exec_body)
        self.assertIn("gate.disprovedPriorSnapshot", exec_body)

        # B4: Continuity pre-check and named OCR honor req.ocr != false; settle checks Stop before post-settle OCR
        cont_start = exec_body.index("if continuityMode && hasSteps && !hasQuery")
        cont_end = exec_body.index("if let reason = continuityDisconnectedReason", cont_start)
        cont_block = exec_body[cont_start:cont_end]
        self.assertIn("req.ocr != false", cont_block)
        self.assertIn("MenuBarController.shared.checkStopped()", cont_block)

        settle_call = exec_body.index("let settled = settleAndWalkAXTree(")
        post_ocr_branch = exec_body.index("if req.ocr == true || shouldAutoEmptyOCR", settle_call)
        between_settle_and_ocr = exec_body[settle_call:post_ocr_branch]
        self.assertIn("MenuBarController.shared.checkStopped()", between_settle_and_ocr)

        # B6: Explicit UID fails closed, blind recovery uses evaluateFreshBlindSpotClick,
        #     and read-only # ax_blind omits CGPreflightScreenCaptureAccess() and suppresses after recovery
        self.assertIn("let stepHasExplicitUid", exec_body)
        self.assertIn("evaluateFreshBlindSpotClick(", exec_body)
        final_blind_idx = exec_body.index("if case .axBlind(let blindReason, let chromeCount, let contentCount) = finalCoverage")
        final_blind_end = exec_body.index("if !stepErrors.isEmpty", final_blind_idx)
        final_blind_block = exec_body[final_blind_idx:final_blind_end]
        self.assertIn("!batchRecoveredViaBlindClick", final_blind_block)
        self.assertIn("screenRecordingPermitted: probedScreenRecording", final_blind_block)
        self.assertNotIn("CGPreflightScreenCaptureAccess()", final_blind_block)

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
    def test_swift_production_helpers_b1_to_b6(self) -> None:
        """Exercises REAL production Swift helpers from fmu_ax.swift for B1-B6 (no stand-in closures)."""
        src = (ROOT / "src" / "fmu" / "native" / "fmu_ax.swift").read_text(encoding="utf-8")

        def section(start: str, end: str) -> str:
            s_idx = src.index(start)
            e_idx = src.index(end, s_idx)
            return src[s_idx:e_idx]

        swift = "\n".join(
            [
                "import Cocoa",
                section("struct NodeRecord", "enum WindowSpec"),
                section("// MARK: - AX Blind-Spot & OCR Recovery", "func invokeMenuBar("),
                r"""
let winFrame = CGRect(x: 100, y: 100, width: 800, height: 600)

// R1: decode actual StepSpec values, including conflicting fallback targets.
let save = try JSONDecoder().decode(StepSpec.self, from: Data(#"{"op":"click","ref":" Save "}"#.utf8))
precondition(save.explicitUidTarget == nil && save.effectiveName == "Save")
for field in ["uid", "ref"] {
    for token in ["@bad", "@a99999", "@o99999"] {
        let data = try JSONSerialization.data(withJSONObject: [field: " \(token) ", "name": "Save"])
        let step = try JSONDecoder().decode(StepSpec.self, from: data)
        precondition(step.explicitUidTarget == token && step.effectiveUid == parseNormalizedAxUid(token))
    }
}
let malformed = try JSONDecoder().decode(StepSpec.self, from: Data(#"{"uid":"bad","name":"@a1"}"#.utf8))
precondition(malformed.effectiveUid == nil && malformed.explicitUidTarget == "bad")

// --- B1: Per-window identity includes PID + real windowID ---
let wk1 = makeWindowIdentityKey(appName: "CanvasApp", pid: 100, windowID: 501, winTitle: "Shared", skipWebArea: false)
let wk2 = makeWindowIdentityKey(appName: "CanvasApp", pid: 100, windowID: 502, winTitle: "Shared", skipWebArea: false)
let wk3 = makeWindowIdentityKey(appName: "CanvasApp", pid: 200, windowID: 501, winTitle: "Shared", skipWebArea: false)
let wkUnknown = makeWindowIdentityKey(appName: "CanvasApp", pid: 100, windowID: kCGNullWindowID, winTitle: "Shared", skipWebArea: false)
precondition(wk1 != wk2, "Same-title windows with distinct windowID must have distinct keys")
precondition(wk1 != wk3, "Distinct PIDs must have distinct keys")
precondition(wkUnknown.contains(":p100:w0:"), "Unknown windowID key must stay bounded")

// --- B2: Exact-window candidate selection + cached capture provenance ---
let cand1 = CaptureWindowCandidate(windowID: 101, pid: 50, frame: CGRect(x: 0, y: 0, width: 400, height: 300), isOnScreen: true)
let cand2 = CaptureWindowCandidate(windowID: 102, pid: 50, frame: CGRect(x: 0, y: 0, width: 900, height: 700), isOnScreen: true)
precondition(
    selectCaptureWindowCandidate(windows: [cand1, cand2], targetPid: 50, targetWindowID: 101, requireExactWindow: true) == cand1
)
// Missing target 103 MUST NOT substitute sibling 102 when requireExactWindow=true
precondition(
    selectCaptureWindowCandidate(windows: [cand1, cand2], targetPid: 50, targetWindowID: 103, requireExactWindow: true) == nil
)
// Unknown targetWindowID=0 MUST return nil when requireExactWindow=true
precondition(
    selectCaptureWindowCandidate(windows: [cand1, cand2], targetPid: 50, targetWindowID: kCGNullWindowID, requireExactWindow: true) == nil
)
// Wrong PID for same windowID MUST return nil when requireExactWindow=true
precondition(
    selectCaptureWindowCandidate(windows: [cand1, cand2], targetPid: 99, targetWindowID: 101, requireExactWindow: true) == nil
)
// Non-exact mode (e.g. Continuity) still prefers exact match when present and falls back only when absent
precondition(
    selectCaptureWindowCandidate(windows: [cand1, cand2], targetPid: 50, targetWindowID: 101, requireExactWindow: false) == cand1
)
precondition(
    selectCaptureWindowCandidate(windows: [cand1, cand2], targetPid: 50, targetWindowID: kCGNullWindowID, requireExactWindow: false) == cand2
)

let cs = CGColorSpaceCreateDeviceRGB()
let ctx = CGContext(data: nil, width: 8, height: 8, bitsPerComponent: 8, bytesPerRow: 32, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
let dummyImg = ctx.makeImage()!
let cap101 = WindowCapture(image: dummyImg, frame: winFrame, windowID: 101)
let cap202 = WindowCapture(image: dummyImg, frame: winFrame, windowID: 202)
let capNull = WindowCapture(image: dummyImg, frame: winFrame, windowID: kCGNullWindowID)
precondition(canReuseCachedCapture(cached: cap101, targetWindowID: 101, requireExactWindow: true))
precondition(!canReuseCachedCapture(cached: cap202, targetWindowID: 101, requireExactWindow: true), "Must refuse cached capture from sibling window")
precondition(!canReuseCachedCapture(cached: capNull, targetWindowID: 101, requireExactWindow: true), "Must refuse cached capture with null windowID")
precondition(!canReuseCachedCapture(cached: cap202, targetWindowID: 101, requireExactWindow: false), "Must refuse mismatched cached windowID even in non-exact mode")

// --- B3: Fresh capture disproving prior OCR snapshot invalidation ---
let priorSnap = [
    NodeRecord(uid: "@o1", structKey: "o1", role: "ocr", label: "Export Canvas", value: "", enabled: true, x: 140, y: 160, w: 160, h: 30),
]
let sameSnap = [
    NodeRecord(uid: "@o1", structKey: "o1", role: "ocr", label: "export   canvas", value: "", enabled: true, x: 141, y: 160, w: 160, h: 30),
]
let swappedSnap = [
    NodeRecord(uid: "@o1", structKey: "o1", role: "ocr", label: "Swapped Label", value: "", enabled: true, x: 140, y: 160, w: 160, h: 30),
]
let movedSnap = [
    NodeRecord(uid: "@o1", structKey: "o1", role: "ocr", label: "Export Canvas", value: "", enabled: true, x: 200, y: 160, w: 160, h: 30),
]
precondition(!freshOCRDisprovedPriorSnapshot(priorRecords: priorSnap, freshRecords: sameSnap, freshCaptureSucceeded: true))
precondition(freshOCRDisprovedPriorSnapshot(priorRecords: priorSnap, freshRecords: swappedSnap, freshCaptureSucceeded: true))
precondition(freshOCRDisprovedPriorSnapshot(priorRecords: priorSnap, freshRecords: movedSnap, freshCaptureSucceeded: true))
precondition(freshOCRDisprovedPriorSnapshot(priorRecords: priorSnap, freshRecords: [], freshCaptureSucceeded: false))

// --- B5: Role/subrole/geometry chrome classification + localized + small body-control negatives ---
let chromeNodesEN = [
    NodeRecord(uid: "@a1", structKey: "k1", role: "button", label: "Close", value: "", enabled: true, x: 112, y: 112, w: 14, h: 14, subrole: "AXCloseButton"),
    NodeRecord(uid: "@a2", structKey: "k2", role: "button", label: "Minimize", value: "", enabled: true, x: 132, y: 112, w: 14, h: 14, subrole: "AXMinimizeButton"),
    NodeRecord(uid: "@a3", structKey: "k3", role: "button", label: "Full Screen", value: "", enabled: true, x: 152, y: 112, w: 14, h: 14, subrole: "AXFullScreenButton"),
    NodeRecord(uid: "@a4", structKey: "k4", role: "statictext", label: "Canvas Studio", value: "", enabled: true, x: 420, y: 112, w: 120, h: 16),
]
let chromeNodesZHWithSubrole = [
    NodeRecord(uid: "@a1", structKey: "k1", role: "button", label: "关闭", value: "", enabled: true, x: 112, y: 112, w: 14, h: 14, subrole: "AXCloseButton"),
    NodeRecord(uid: "@a2", structKey: "k2", role: "button", label: "最小化", value: "", enabled: true, x: 132, y: 112, w: 14, h: 14, subrole: "AXMinimizeButton"),
    NodeRecord(uid: "@a3", structKey: "k3", role: "button", label: "全屏幕", value: "", enabled: true, x: 152, y: 112, w: 14, h: 14, subrole: "AXFullScreenButton"),
    NodeRecord(uid: "@a4", structKey: "k4", role: "statictext", label: "", value: "画布工作台", enabled: true, x: 420, y: 112, w: 120, h: 16),
]
let chromeNodesZHNoSubrole = [
    NodeRecord(uid: "@a1", structKey: "k1", role: "button", label: "关闭", value: "", enabled: true, x: 112, y: 112, w: 14, h: 14),
    NodeRecord(uid: "@a2", structKey: "k2", role: "button", label: "最小化", value: "", enabled: true, x: 132, y: 112, w: 14, h: 14),
    NodeRecord(uid: "@a3", structKey: "k3", role: "button", label: "全屏幕", value: "", enabled: true, x: 152, y: 112, w: 14, h: 14),
]

// Missing Accessibility permission is NEVER classified as AX-blind
precondition(classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: false, prunedBrowserWebArea: false, continuityMode: false) == .axPermissionDenied)
precondition(classifyAXSurface(nodes: chromeNodesEN, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: false, prunedBrowserWebArea: false, continuityMode: false) == .axPermissionDenied)

// Pruned browser web area & Continuity are NOT classified as generic AX-blind
precondition(classifyAXSurface(nodes: chromeNodesEN, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: true, continuityMode: false) == .prunedBrowserWebArea)
precondition(classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "iPhone Mirroring", axTrusted: true, prunedBrowserWebArea: false, continuityMode: true) == .continuityStream)

// EN & localized ZH chrome-only windows MUST classify as axBlind(window_chrome_only)
precondition(classifyAXSurface(nodes: chromeNodesEN, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .axBlind(reason: "window_chrome_only", chromeNodeCount: 4, contentNodeCount: 0))
precondition(classifyAXSurface(nodes: chromeNodesZHWithSubrole, winFrame: winFrame, winTitle: "画布工作台", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .axBlind(reason: "window_chrome_only", chromeNodeCount: 4, contentNodeCount: 0))
precondition(classifyAXSurface(nodes: chromeNodesZHNoSubrole, winFrame: winFrame, winTitle: "画布工作台", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .axBlind(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0))
precondition(classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .axBlind(reason: "empty_ax_tree", chromeNodeCount: 0, contentNodeCount: 0))

// B5 negatives: small body controls (Zoom/Close/关闭), wide top button, and top value-bearing statictext MUST stay .healthy!
let smallBodyZoom = NodeRecord(uid: "@a10", structKey: "k10", role: "button", label: "Zoom", value: "", enabled: true, x: 400, y: 360, w: 40, h: 32)
let smallBodyClose = NodeRecord(uid: "@a11", structKey: "k11", role: "button", label: "Close", value: "", enabled: true, x: 460, y: 360, w: 44, h: 32)
let smallBodyZHClose = NodeRecord(uid: "@a12", structKey: "k12", role: "button", label: "关闭", value: "", enabled: true, x: 400, y: 360, w: 40, h: 32)
let wideTopClose = NodeRecord(uid: "@a13", structKey: "k13", role: "button", label: "Close", value: "", enabled: true, x: 600, y: 112, w: 100, h: 28)
let topValueStatic = NodeRecord(uid: "@a14", structKey: "k14", role: "statictext", label: "", value: "Status: Ready", enabled: true, x: 220, y: 112, w: 140, h: 18)
precondition(classifyAXSurface(nodes: [smallBodyZoom, smallBodyClose], winFrame: winFrame, winTitle: "Viewer", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .healthy)
precondition(classifyAXSurface(nodes: chromeNodesEN + [smallBodyZoom], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .healthy)
precondition(classifyAXSurface(nodes: [smallBodyZHClose], winFrame: winFrame, winTitle: "弹窗", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .healthy)
precondition(classifyAXSurface(nodes: [wideTopClose], winFrame: winFrame, winTitle: "ToolbarApp", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .healthy)
precondition(classifyAXSurface(nodes: [topValueStatic], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false) == .healthy)

// --- B6: Titlebar statictext substring non-interception, cleared title, unknown windowID consistency ---
let clickPreferred: Set<String> = ["button", "link", "menuitem", "tab", "checkbox", "radiobutton", "popupbutton", "switch", "disclosuretriangle", "row", "cell", "textfield", "textarea", "searchfield", "combobox"]
// click("Canvas") MUST NOT match titlebar statictext "Canvas Studio"
precondition(
    matchAXNodeIndex(nodes: chromeNodesEN, candidates: ["canvas"], roleFilter: nil, preferredRoles: clickPreferred, winFrame: winFrame, winTitle: "Canvas Studio") == nil,
    "Titlebar statictext must not intercept substring click"
)
// click("Close") MUST still match real titlebar Close button
precondition(
    matchAXNodeIndex(nodes: chromeNodesEN, candidates: ["close"], roleFilter: nil, preferredRoles: clickPreferred, winFrame: winFrame, winTitle: "Canvas Studio") == 0
)
// Body statictext substring still works on healthy window
let bodyStatic = NodeRecord(uid: "@a20", structKey: "k20", role: "statictext", label: "Canvas Settings", value: "", enabled: true, x: 200, y: 300, w: 140, h: 20)
precondition(
    matchAXNodeIndex(nodes: chromeNodesEN + [bodyStatic], candidates: ["canvas"], roleFilter: nil, preferredRoles: clickPreferred, winFrame: winFrame, winTitle: "Canvas Studio") == 4
)
// Explicit roleFilter="statictext" preserves explicit behavior
precondition(
    matchAXNodeIndex(nodes: chromeNodesEN, candidates: ["canvas"], roleFilter: "statictext", preferredRoles: nil, winFrame: winFrame, winTitle: "Canvas Studio") == 3
)

// Unknown windowID consistency (REPRO4) & cleared title detection (REPRO5)
let nullMeta = OCRSnapshotMeta(pid: 50, windowID: kCGNullWindowID, winTitle: "Doc A", frame: winFrame, mutatedSinceCapture: false)
precondition(
    evaluateOCRCacheFreshness(meta: nullMeta, currentPid: 50, liveWindowID: kCGNullWindowID, liveTitle: "Doc A", liveFrame: winFrame, hasRecords: true) == .stale(reason: "window_identity_changed")
)
let validMeta = OCRSnapshotMeta(pid: 50, windowID: 101, winTitle: "Doc A", frame: winFrame, mutatedSinceCapture: false)
// R2: synthetic Quartz dictionaries are the only source of non-AX window evidence.
func window(_ id: CGWindowID, pid: pid_t = 50, title: String = "Doc A", frame: CGRect = winFrame, visible: Bool = true) -> [String: Any] {
    [kCGWindowNumber as String: id, kCGWindowOwnerPID as String: pid, kCGWindowLayer as String: 0,
     kCGWindowIsOnscreen as String: visible, kCGWindowName as String: title,
     kCGWindowBounds as String: frame.dictionaryRepresentation]
}
func checkIdentity(_ windows: [[String: Any]], ax: CGWindowID = 0, continuity: Bool = true,
                   explicit: Bool = false, alive: Bool = true, meta: OCRSnapshotMeta = validMeta) -> OCRCacheStatus {
    let id = liveOCRWindowID(pid: 50, live: (ax, "Doc A", winFrame, alive), continuityMode: continuity,
                             hasExplicitWindowSelector: explicit, windowInfo: { windows })
    return evaluateOCRCacheFreshness(meta: meta, currentPid: 50, liveWindowID: id, liveTitle: "Doc A",
                                     liveFrame: winFrame, hasRecords: true)
}
let changed = OCRCacheStatus.stale(reason: "window_identity_changed")
let unique = [window(101), window(102, pid: 99)]
precondition(checkIdentity(unique) == .fresh)
precondition(checkIdentity([], ax: 101) == .fresh)
precondition(checkIdentity(unique, ax: 102) == changed)
precondition(checkIdentity(unique, continuity: false) == changed)
precondition(checkIdentity(unique, explicit: true) == changed)
precondition(checkIdentity(unique, alive: false) == changed)
precondition(checkIdentity(unique, meta: nullMeta) == changed)
precondition(checkIdentity([]) == changed)
precondition(checkIdentity([window(102)]) == changed)
precondition(checkIdentity([window(101, pid: 99)]) == changed)
precondition(checkIdentity([window(101), window(102)]) == changed)
precondition(checkIdentity([window(101, title: "Doc B")]) == changed)
precondition(checkIdentity([window(101, frame: winFrame.offsetBy(dx: 20, dy: 0))]) == changed)
precondition(checkIdentity([window(101, visible: false)]) == changed)
precondition(
    evaluateOCRCacheFreshness(meta: validMeta, currentPid: 50, liveWindowID: 101, liveTitle: "", liveFrame: winFrame, hasRecords: true) == .stale(reason: "window_title_changed"),
    "Cleared title must invalidate OCR cache"
)
precondition(
    verifyLiveWindowBeforeDispatch(processAlive: true, capturedWindowID: 101, liveWindowID: 101, expectedTitle: "Doc A", liveTitle: "", capturedFrame: winFrame, liveFrame: winFrame, clickPoint: CGPoint(x: 200, y: 200)) == "window_title_changed",
    "Cleared title must abort pre-dispatch check"
)
let untitledMeta = OCRSnapshotMeta(pid: 50, windowID: 101, winTitle: "", frame: winFrame, mutatedSinceCapture: false)
precondition(
    evaluateOCRCacheFreshness(meta: untitledMeta, currentPid: 50, liveWindowID: 101, liveTitle: "", liveFrame: winFrame, hasRecords: true) == .fresh
)
precondition(
    evaluateOCRCacheFreshness(meta: untitledMeta, currentPid: 50, liveWindowID: 101, liveTitle: "Doc B", liveFrame: winFrame, hasRecords: true) == .stale(reason: "window_title_changed")
)

// --- 1x/2x scale-invariant Vision bbox mapping on zero, nonzero, and negative multi-monitor origins ---
let normBox = CGRect(x: 0.25, y: 0.70, width: 0.20, height: 0.10)
let mapZero = mapVisionBoxToWindowRect(bbox: normBox, winFrame: CGRect(x: 0, y: 0, width: 400, height: 300))
precondition(mapZero.cx == 140 && mapZero.cy == 75 && mapZero.w == 80 && mapZero.h == 30)
let mapNonZero = mapVisionBoxToWindowRect(bbox: normBox, winFrame: CGRect(x: 320, y: 180, width: 460, height: 300))
precondition(mapNonZero.cx == 481 && mapNonZero.cy == 255 && mapNonZero.w == 92 && mapNonZero.h == 30)
let negFrame = CGRect(x: -1440, y: -120, width: 460, height: 300)
let mapNeg = mapVisionBoxToWindowRect(bbox: normBox, winFrame: negFrame)
precondition(mapNeg.cx == -1279 && mapNeg.cy == -45 && mapNeg.w == 92 && mapNeg.h == 30)
precondition(negFrame.contains(CGPoint(x: mapNeg.cx, y: mapNeg.cy)))

// --- EN/ZH exact normalized matching + substring & duplicate negatives ---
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
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Save", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Export", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "保存", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "导出", liveFrame: winFrame) == .notFound)
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "  export canvas ", liveFrame: winFrame) == .matched(ocrRecs[0]))
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: " 确认导出 ", liveFrame: winFrame) == .matched(ocrRecs[2]))
if case .ambiguous(_, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Duplicate", liveFrame: winFrame) {
    precondition(m.count == 2)
} else { preconditionFailure("Expected ambiguous EN") }
if case .ambiguous(_, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "确认", liveFrame: winFrame) {
    precondition(m.count == 2)
} else { preconditionFailure("Expected ambiguous ZH") }
precondition(matchOCRTargetSafely(records: ocrRecs, uid: "@o9", name: nil, liveFrame: winFrame) == .outOfBounds(ocrRecs[8]))

// --- Read-only # ax_blind formatting ---
let firstNotice = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: nil, includeHint: true)
precondition(firstNotice.contains("screen_recording=not_checked") && firstNotice.contains("hint=\""))
let warmNotice = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: nil, includeHint: false)
precondition(warmNotice == "# ax_blind reason=\"window_chrome_only\" content_els=0 chrome_els=3 screen_recording=not_checked")
let deniedNotice = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: false, includeHint: true)
precondition(deniedNotice.contains("screen_recording=denied") && deniedNotice.contains("no prompt"))

// --- B4 & B6: Real production evaluateFreshBlindSpotClick exercising Stop before capture, after capture, immediately before dispatch, and live move/disappearance ---
let tmpStop = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("fmu-prod-stop-\(UUID().uuidString).json")
defer { try? FileManager.default.removeItem(at: tmpStop) }
let isStoppedFromFile: () -> Bool = { FileManager.default.fileExists(atPath: tmpStop.path) }

// 1. Stop BEFORE capture -> 0 captures, 0 live checks
try? "{\"stopped\":true}\n".write(to: tmpStop, atomically: true, encoding: .utf8)
var capCalls = 0
var liveCalls = 0
let resBefore = evaluateFreshBlindSpotClick(
    rawName: "Export Canvas",
    expectedTitle: "Canvas",
    priorRecords: priorSnap,
    isStopped: isStoppedFromFile,
    performFreshCapture: { capCalls += 1; return (ocrRecs, winFrame, 101, true) },
    readLiveIdentity: { liveCalls += 1; return (101, "Canvas", winFrame, true) }
)
precondition(resBefore.result == .stopped && capCalls == 0 && liveCalls == 0)
precondition(!resBefore.disprovedPriorSnapshot)
try? FileManager.default.removeItem(at: tmpStop)

// 2. Stop AFTER capture before live check/dispatch -> 1 capture, 0 live checks, .stopped
capCalls = 0; liveCalls = 0
let resAfterCap = evaluateFreshBlindSpotClick(
    rawName: "Export Canvas",
    expectedTitle: "Canvas",
    priorRecords: priorSnap,
    isStopped: isStoppedFromFile,
    performFreshCapture: {
        capCalls += 1
        try? "{\"stopped\":true}\n".write(to: tmpStop, atomically: true, encoding: .utf8)
        return (ocrRecs, winFrame, 101, true)
    },
    readLiveIdentity: { liveCalls += 1; return (101, "Canvas", winFrame, true) }
)
precondition(resAfterCap.result == .stopped && capCalls == 1 && liveCalls == 0)
precondition(resAfterCap.disprovedPriorSnapshot, "A completed capture still disproves the old snapshot")
try? FileManager.default.removeItem(at: tmpStop)

// 3. Stop IMMEDIATELY before dispatch (during live identity recheck) -> .stopped
capCalls = 0; liveCalls = 0
let resPreDispatch = evaluateFreshBlindSpotClick(
    rawName: "Export Canvas",
    expectedTitle: "Canvas",
    priorRecords: priorSnap,
    isStopped: isStoppedFromFile,
    performFreshCapture: { capCalls += 1; return (ocrRecs, winFrame, 101, true) },
    readLiveIdentity: {
        liveCalls += 1
        try? "{\"stopped\":true}\n".write(to: tmpStop, atomically: true, encoding: .utf8)
        return (101, "Canvas", winFrame, true)
    }
)
precondition(resPreDispatch.result == .stopped && capCalls == 1 && liveCalls == 1)
try? FileManager.default.removeItem(at: tmpStop)

// 4. Mid-OCR move / disappearance -> .liveRecheckFailed
let resMoved = evaluateFreshBlindSpotClick(
    rawName: "Export Canvas",
    expectedTitle: "Canvas",
    priorRecords: priorSnap,
    isStopped: isStoppedFromFile,
    performFreshCapture: { (ocrRecs, winFrame, 101, true) },
    readLiveIdentity: { (101, "Canvas", CGRect(x: 160, y: 100, width: 800, height: 600), true) }
)
precondition(resMoved.result == .liveRecheckFailed(reason: "window_frame_changed"))

let resVanished = evaluateFreshBlindSpotClick(
    rawName: "Export Canvas",
    expectedTitle: "Canvas",
    priorRecords: priorSnap,
    isStopped: isStoppedFromFile,
    performFreshCapture: { (ocrRecs, winFrame, 101, true) },
    readLiveIdentity: { (kCGNullWindowID, "Canvas", .zero, true) }
)
precondition(resVanished.result == .liveRecheckFailed(reason: "window_identity_changed"))

// 5. Clean unstopped match -> .matched
let resClean = evaluateFreshBlindSpotClick(
    rawName: "Export Canvas",
    expectedTitle: "Canvas",
    priorRecords: priorSnap,
    isStopped: isStoppedFromFile,
    performFreshCapture: { (ocrRecs, winFrame, 101, true) },
    readLiveIdentity: { (101, "Canvas", winFrame, true) }
)
precondition(resClean.result == .matched(ocrRecs[0], capturedWindowID: 101, capturedFrame: winFrame))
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
    def _run_fixture_session(self, require_screen_recording: bool, body) -> None:
        if os.environ.get("CI") and not os.environ.get("FMU_RUN_LIVE_MACOS_FIXTURES"):
            self.skipTest("Live macOS GUI fixture skipped on untrusted CI (set FMU_RUN_LIVE_MACOS_FIXTURES=1 locally)")
        ax_trusted, sr_permitted = _probe_macos_permissions()
        if not ax_trusted:
            self.skipTest("Accessibility permission not granted in this test session")
        if require_screen_recording and not sr_permitted:
            self.skipTest("Screen Recording permission not granted in this test session")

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
                "FMU_PREVIEW": "0",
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
                    body(
                        tmp_path=tmp_path,
                        sock_path=sock_path,
                        stop_file=stop_file,
                        swap_trigger=swap_trigger,
                        move_trigger=move_trigger,
                        close_trigger=close_trigger,
                        events=_events,
                    )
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

    @unittest.skipUnless(sys.platform == "darwin", "macOS fixture verification")
    def test_isolated_ax_only_and_safety_fixtures(self) -> None:
        """Isolated macOS AX-only fixtures (no Screen Recording required): healthy AX, chrome-only read,
        refused ops, explicit failed AX UID + name (B6), mixed same-title AX isolation, and Stop during wait (B4)."""

        def _body(tmp_path, sock_path, stop_file, swap_trigger, move_trigger, close_trigger, events) -> None:
            # 1. Healthy AX app (FmuOrdersFixture): zero # ax_blind, zero [ocr:
            orders_snap = _send_ax_json(sock_path, {"app": "FmuOrdersFixture", "diff": False})
            self.assertIn("Ticket", orders_snap)
            self.assertNotIn("# ax_blind", orders_snap)
            self.assertNotIn("[ocr:", orders_snap)

            orders_diff = _send_ax_json(sock_path, {"app": "FmuOrdersFixture", "diff": True})
            self.assertIn("= unchanged", orders_diff)
            self.assertNotIn("# ax_blind", orders_diff)

            # R1: stale/malformed references must never press the supplied Save label.
            receipt = tmp_path / "receipt.txt"
            for field, token in (
                ("uid", "bad"), ("ref", "@bad"), ("uid", "@a99999"),
                ("ref", "@a99999"), ("uid", "@o99999"), ("ref", "@o99999"),
            ):
                refused = _send_ax_json(sock_path, {
                    "app": "FmuOrdersFixture",
                    "steps": [{"op": "click", field: f" {token} ", "name": "Save"}],
                })
                error = f"stale OCR target {token}" if token.startswith("@o") else f"target not found ({token})"
                self.assertIn(error, refused)
                self.assertNotIn("# ocr_recovery", refused)
                self.assertFalse(receipt.exists(), refused)

            missing = _send_ax_json(sock_path, {
                "app": "FmuOrdersFixture",
                "steps": [{"op": "click", "ref": "Save", "name": "Missing"}],
            })
            self.assertIn("target not found (Missing)", missing)
            self.assertFalse(receipt.exists())
            saved = _send_ax_json(sock_path, {
                "app": "FmuOrdersFixture",
                "steps": [{"op": "set", "name": "Ticket", "value": "T42"}, {"op": "click", "ref": "Save"}],
            })
            self.assertNotIn("target not found", saved)
            self.assertEqual(receipt.read_text(), "T42")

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
            self.assertEqual(len(events()), 0)

            # 3. Refused auto-set, auto-longPress, ocr=false, and explicit failed AX UID + name (B6)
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

            # B6: Explicit failed AX UID accompanied by name MUST fail closed (no OCR recovery!)
            ref_uid_with_name = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "window": "FmuCanvasFixture",
                    "steps": [{"op": "click", "uid": "@a99999", "name": "Export Canvas"}],
                },
            )
            self.assertIn("target not found (@a99999)", ref_uid_with_name)
            self.assertNotIn("# ocr_recovery", ref_uid_with_name)
            self.assertEqual(len(events()), 0)

            # 4. B1: Mixed healthy / AX-blind same-title windows ("FmuMixedTitle") in BOTH orders (AX read + diff)
            mixed_indices: dict[str, int] = {}
            for idx in range(1, 7):
                probe = _send_ax_json(
                    sock_path,
                    {"app": "FmuCanvasFixture", "windowIndex": idx, "diff": False},
                )
                if 'win="FmuMixedTitle"' in probe:
                    if 'button "Export"' in probe:
                        mixed_indices["healthy"] = idx
                    elif '# ax_blind reason="window_chrome_only"' in probe:
                        mixed_indices["blind"] = idx
            self.assertEqual(set(mixed_indices.keys()), {"healthy", "blind"}, f"Missing mixed windows: {mixed_indices}")

            # Order A: reset -> read healthy -> diff blind (MUST see # ax_blind with blind's els, NOT healthy's nodes!)
            _send_ax_json(sock_path, {"reset": True})
            h_a = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": mixed_indices["healthy"], "diff": False})
            self.assertIn('button "Export"', h_a)
            self.assertNotIn("# ax_blind", h_a)
            b_a = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": mixed_indices["blind"], "diff": True})
            self.assertIn('# ax_blind reason="window_chrome_only"', b_a)
            self.assertNotIn('button "Export"', b_a)
            b_a_snap = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": mixed_indices["blind"], "diff": False})
            self.assertIn('# ax_blind reason="window_chrome_only"', b_a_snap)
            self.assertNotIn('button "Export"', b_a_snap)

            # Order B: reset -> read blind -> diff healthy (MUST NOT inherit blind's # ax_blind) -> click healthy Export
            _send_ax_json(sock_path, {"reset": True})
            b_b = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": mixed_indices["blind"], "diff": False})
            self.assertIn('# ax_blind reason="window_chrome_only"', b_b)
            h_b_diff = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": mixed_indices["healthy"], "diff": True})
            self.assertNotIn("# ax_blind", h_b_diff)
            h_b = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": mixed_indices["healthy"], "diff": False})
            self.assertIn('button "Export"', h_b)
            self.assertNotIn("# ax_blind", h_b)
            export_uid = re.search(r'(@a\d+) button "Export"', h_b)
            self.assertIsNotNone(export_uid, h_b)
            sibling = _send_ax_json(sock_path, {
                "app": "FmuCanvasFixture",
                "windowIndex": mixed_indices["blind"],
                "steps": [{"op": "click", "ref": export_uid[1], "name": "Export"}],
            })
            self.assertIn(f"target not found ({export_uid[1]})", sibling)
            self.assertEqual(events(), [])
            click_h = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "windowIndex": mixed_indices["healthy"],
                    "steps": [{"op": "click", "name": "Export"}],
                },
            )
            self.assertNotIn("! errors:", click_h)
            self.assertNotIn("# ocr_recovery", click_h)
            time.sleep(0.1)
            evs = events()
            self.assertEqual(evs, ["ax_btn mixed_healthy Export"])

            # 5. Target disappearance: close main window while sibling FmuDecoyWindow has "Export Canvas"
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
            self.assertEqual(len(events()), 1)

            # 6. B4: User stop before capture AND during wait before follow-up step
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

            def _trigger_stop_soon() -> None:
                time.sleep(0.05)
                stop_file.write_text('{"stopped": true}\n', encoding="utf-8")

            t = threading.Thread(target=_trigger_stop_soon, daemon=True)
            t.start()
            stopped_mid_wait = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "window": "FmuDecoyWindow",
                    "steps": [
                        {"op": "wait", "ms": 400},
                        {"op": "click", "name": "Decoy Target"},
                    ],
                },
            )
            t.join(timeout=2)
            stop_file.unlink(missing_ok=True)
            self.assertIn("[USER_STOPPED]", stopped_mid_wait)
            self.assertEqual(len(events()), 1)

        self._run_fixture_session(require_screen_recording=False, body=_body)

    @unittest.skipUnless(sys.platform == "darwin", "macOS fixture verification")
    def test_isolated_screen_recording_ocr_recovery_and_b1_b6_e2e(self) -> None:
        """Isolated macOS live OCR recovery & B1-B6 end-to-end tests (explicitly skips if Screen Recording denied)."""

        def _body(tmp_path, sock_path, stop_file, swap_trigger, move_trigger, close_trigger, events) -> None:
            expected_clicks = 0

            # 1. EN & ZH substring negatives + titlebar statictext substring non-interception (B6) + unrelated text non-leak
            en_sub = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "click", "name": "Save"}]},
            )
            self.assertIn("no exact normalized match (substring matches refused)", en_sub)
            self.assertNotIn("Unrelated Secret Banner", en_sub)
            self.assertNotIn("[ocr:", en_sub)

            zh_sub = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "click", "name": "保存"}]},
            )
            self.assertIn("no exact normalized match (substring matches refused)", zh_sub)
            self.assertNotIn("Unrelated Secret Banner", zh_sub)
            self.assertNotIn("[ocr:", zh_sub)

            # B6: Substring of window title ("FmuCanvas" vs "FmuCanvasFixture") MUST NOT click titlebar statictext
            title_sub = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "click", "name": "FmuCanvas"}]},
            )
            self.assertIn("no exact normalized match (substring matches refused)", title_sub)
            self.assertNotIn("# ocr_recovery", title_sub)

            # Ambiguous duplicate refused
            ambig = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "click", "name": "Duplicate"}]},
            )
            self.assertIn('ambiguous OCR target "duplicate"', ambig)
            self.assertNotIn("Unrelated Secret Banner", ambig)
            self.assertEqual(events(), [])

            # 2. B3: Refused non-main `type` in same batch MUST NOT reset blindSpotFailed (duplicate capture still suppressed)
            dup_batch = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "window": "FmuDecoyWindow",
                    "steps": [
                        {"op": "click", "name": "Missing A"},
                        {"op": "type", "value": "x"},
                        {"op": "click", "name": "Missing B"},
                    ],
                },
            )
            self.assertIn("main=false", dup_batch)
            self.assertIn("type refused on non-main window", dup_batch)
            self.assertIn("duplicate capture suppressed", dup_batch)
            self.assertNotIn("[ocr:", dup_batch)
            self.assertEqual(len(events()), 0)

            # 3. Positive EN exact click ("Export Canvas") + B6 suppresses redundant # ax_blind after recovery
            en_pos = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "click", "name": "Export Canvas"}]},
            )
            self.assertNotIn("! errors:", en_pos)
            self.assertIn('# ocr_recovery op=click target="Export Canvas"', en_pos)
            self.assertNotIn("# ax_blind", en_pos)
            self.assertNotIn("Unrelated Secret Banner", en_pos)
            time.sleep(0.1)
            expected_clicks += 1
            evs = events()
            self.assertEqual(len(evs), expected_clicks)
            _, tag1, x1, y1 = evs[-1].split()
            self.assertEqual(tag1, "main")
            self.assertTrue(20.0 <= float(x1) <= 270.0 and 10.0 <= float(y1) <= 68.0, f"Bad EN hit: {evs[-1]}")

            # 4. Positive ZH exact click ("确认导出") via .accurate Vision OCR + no redundant # ax_blind
            zh_pos = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "click", "name": "确认导出"}]},
            )
            self.assertNotIn("! errors:", zh_pos)
            self.assertIn('# ocr_recovery op=click target="确认导出"', zh_pos)
            self.assertNotIn("# ax_blind", zh_pos)
            self.assertNotIn("Unrelated Secret Banner", zh_pos)
            time.sleep(0.1)
            expected_clicks += 1
            evs = events()
            self.assertEqual(len(evs), expected_clicks)
            _, tag2, x2, y2 = evs[-1].split()
            self.assertEqual(tag2, "main")
            self.assertTrue(265.0 <= float(x2) <= 440.0 and 10.0 <= float(y2) <= 68.0, f"Bad ZH hit: {evs[-1]}")

            # 5. B2 + B3: [screenshot, ocr, refused non-main key, click("@oN")] on non-main FmuDecoyWindow
            #    Refused key on non-main window MUST NOT invalidate fresh @oN cache, and cachedCapture preserves exact windowID
            shot_path = str(tmp_path / "decoy-shot.png")
            combo_pre = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "window": "FmuDecoyWindow",
                    "steps": [
                        {"op": "screenshot", "value": shot_path},
                        {"op": "ocr"},
                    ],
                },
            )
            self.assertIn("main=false", combo_pre)
            self.assertTrue(Path(shot_path).exists())
            m_dec = re.search(r'@ocr text "Decoy Target" \([^)]+\) \[(@o\d+)\]', combo_pre)
            self.assertIsNotNone(m_dec, f"Expected Decoy Target UID in:\n{combo_pre}")
            decoy_uid = m_dec.group(1)

            refused_key_then_click = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "window": "FmuDecoyWindow",
                    "steps": [
                        {"op": "key", "key": "a"},
                        {"op": "click", "uid": decoy_uid},
                    ],
                },
            )
            self.assertIn("refused on non-main window", refused_key_then_click)
            self.assertNotIn("mutated_since_ocr", refused_key_then_click)
            time.sleep(0.1)
            expected_clicks += 1
            evs = events()
            self.assertEqual(len(evs), expected_clicks)
            self.assertTrue(evs[-1].startswith("click decoy "), f"Expected decoy click, got: {evs[-1]}")

            # 6. B1: Mixed healthy / AX-blind same-title windows ("FmuMixedTitle") click isolation
            #    Read healthy window first -> click("Export") on AX-blind sibling MUST hit mixed_blind (0 clicks on mixed_healthy!)
            mixed_indices: dict[str, int] = {}
            for idx in range(1, 7):
                probe = _send_ax_json(
                    sock_path,
                    {"app": "FmuCanvasFixture", "windowIndex": idx, "diff": False},
                )
                if 'win="FmuMixedTitle"' in probe:
                    if 'button "Export"' in probe:
                        mixed_indices["healthy"] = idx
                    elif '# ax_blind reason="window_chrome_only"' in probe:
                        mixed_indices["blind"] = idx
            self.assertEqual(set(mixed_indices.keys()), {"healthy", "blind"})

            _send_ax_json(sock_path, {"reset": True})
            _ = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": mixed_indices["healthy"], "diff": False})
            blind_click = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "windowIndex": mixed_indices["blind"],
                    "steps": [{"op": "click", "name": "Export"}],
                },
            )
            self.assertNotIn("! errors:", blind_click)
            self.assertIn('# ocr_recovery op=click target="Export"', blind_click)
            time.sleep(0.1)
            expected_clicks += 1
            evs = events()
            self.assertEqual(len(evs), expected_clicks)
            self.assertTrue(evs[-1].startswith("click mixed_blind "), f"Must click mixed_blind, got: {evs[-1]}")
            self.assertFalse(any(e.startswith("ax_btn mixed_healthy") for e in evs), f"Healthy sibling clicked unexpectedly: {evs}")

            # 7. B1: Same-title multi-window OCR isolation ("FmuSharedCanvas") + alternating OCR summary independence
            shared_indices: dict[str, int] = {}
            for idx in range(1, 7):
                probe = _send_ax_json(sock_path, {"app": "FmuCanvasFixture", "windowIndex": idx, "diff": False})
                if 'win="FmuSharedCanvas"' in probe:
                    ocr_w = _send_ax_json(
                        sock_path,
                        {"app": "FmuCanvasFixture", "windowIndex": idx, "steps": [{"op": "ocr"}]},
                    )
                    if "Alpha Target" in ocr_w:
                        shared_indices["alpha"] = idx
                    elif "Beta Target" in ocr_w:
                        shared_indices["beta"] = idx
            self.assertEqual(set(shared_indices.keys()), {"alpha", "beta"})

            # Verify alternating OCR on same-title windows stays isolated per windowID (no cross-window text leakage)
            ocr_a2 = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "windowIndex": shared_indices["alpha"], "steps": [{"op": "ocr"}]},
            )
            ocr_b2 = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "windowIndex": shared_indices["beta"], "steps": [{"op": "ocr"}]},
            )
            self.assertIn("Alpha Target", ocr_a2)
            self.assertNotIn("Beta Target", ocr_a2)
            self.assertIn("Beta Target", ocr_b2)
            self.assertNotIn("Alpha Target", ocr_b2)

            cross_miss = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "windowIndex": shared_indices["beta"],
                    "steps": [{"op": "click", "name": "Alpha Target"}],
                },
            )
            self.assertIn("no exact normalized match", cross_miss)
            self.assertEqual(len(events()), expected_clicks)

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
            evs = events()
            self.assertEqual(len(evs), expected_clicks)
            self.assertTrue(evs[-1].startswith("click shared2 "), f"Expected shared2 click, got: {evs[-1]}")

            # 8. B3: Same-frame redraw negative + invalidating prior cached @oN after fresh capture disproves snapshot!
            pre_swap_ocr = _send_ax_json(
                sock_path,
                {"app": "FmuCanvasFixture", "window": "FmuCanvasFixture", "steps": [{"op": "ocr"}]},
            )
            m_pre = re.search(r'@ocr text "Export Canvas" \([^)]+\) \[(@o\d+)\]', pre_swap_ocr)
            self.assertIsNotNone(m_pre, f"Expected Export Canvas UID before swap:\n{pre_swap_ocr}")
            pre_swap_uid = m_pre.group(1)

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
            self.assertEqual(len(events()), expected_clicks)

            # Immediately clicking the prior cached @oN UID MUST now be rejected as stale (mutated_since_ocr), 0 clicks!
            stale_uid_after_swap = _send_ax_json(
                sock_path,
                {
                    "app": "FmuCanvasFixture",
                    "window": "FmuCanvasFixture",
                    "steps": [{"op": "click", "uid": pre_swap_uid, "name": "Swapped Label"}],
                },
            )
            self.assertIn("mutated_since_ocr", stale_uid_after_swap)
            self.assertEqual(len(events()), expected_clicks)

            # 9. Window move invalidates explicit @oN cache (window_frame_changed) -> 0 clicks!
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
                    "steps": [{"op": "click", "ref": swapped_uid, "name": "Swapped Label"}],
                },
            )
            self.assertIn("window_frame_changed", moved_uid_click)
            self.assertEqual(len(events()), expected_clicks)

        self._run_fixture_session(require_screen_recording=True, body=_body)


if __name__ == "__main__":
    unittest.main()
