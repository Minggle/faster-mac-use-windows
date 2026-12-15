# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Regression tests for native macOS AX blind-spot detection, scoped OCR recovery, and safety guards."""

from __future__ import annotations

import json
import os
from pathlib import Path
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
    let clickLogURL: URL
    var movedOnce = false

    init(frame: NSRect, clickLogURL: URL) {
        self.clickLogURL = clickLogURL
        super.init(frame: frame)
    }

    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func isAccessibilityElement() -> Bool { false }
    override func accessibilityChildren() -> [Any]? { [] }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.white.setFill()
        dirtyRect.fill()

        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.boldSystemFont(ofSize: 22),
            .foregroundColor: NSColor.black,
        ]
        let items: [(String, NSRect)] = [
            ("Export Canvas", NSRect(x: 40, y: 40, width: 240, height: 40)),
            ("Save", NSRect(x: 40, y: 130, width: 120, height: 40)),
            ("Save", NSRect(x: 260, y: 130, width: 120, height: 40)),
            ("Canvas Ready", NSRect(x: 40, y: 210, width: 240, height: 40)),
        ]
        for (text, rect) in items {
            NSColor(white: 0.92, alpha: 1.0).setFill()
            rect.fill()
            NSString(string: text).draw(in: rect.insetBy(dx: 8, dy: 6), withAttributes: attrs)
        }
    }

    override func mouseDown(with event: NSEvent) {
        let loc = convert(event.locationInWindow, from: nil)
        let line = String(format: "click %.1f %.1f\n", loc.x, loc.y)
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
}

let args = CommandLine.arguments
let clickLogURL = URL(fileURLWithPath: args[1])
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let win = NSWindow(
    contentRect: NSRect(x: 160, y: 180, width: 460, height: 300),
    styleMask: [.titled, .closable, .miniaturizable, .resizable],
    backing: .buffered,
    defer: false
)
win.title = "CanvasFixture179"
let view = CanvasView(frame: win.contentView!.bounds, clickLogURL: clickLogURL)
view.autoresizingMask = [.width, .height]
win.contentView = view
NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { ev in
    let pt = ev.locationInWindow
    let contentRect = win.contentRect(forFrameRect: win.frame)
    let relX = pt.x - contentRect.origin.x
    let relY = (contentRect.origin.y + contentRect.height) - pt.y
    let line = String(format: "click %.1f %.1f\n", relX, relY)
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
    return ev
}
win.orderBack(nil)
DispatchQueue.main.async {
    print("READY \(ProcessInfo.processInfo.processIdentifier) \(win.windowNumber)")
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
        # Must never invoke the prompting API CGRequestScreenCaptureAccess
        self.assertNotIn("CGRequestScreenCaptureAccess", swift_src)
        # Must check !AXIsProcessTrusted() before findApp() in executeRequest
        exec_idx = swift_src.index("func executeRequest(_ req: BatchRequest)")
        trust_idx = swift_src.index("if !AXIsProcessTrusted()", exec_idx)
        find_idx = swift_src.index("guard var app = findApp(", exec_idx)
        self.assertLess(trust_idx, find_idx)

        # No guessed provider/app probes in tracked runtime code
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

    def test_mcp_schema_and_tracked_skills_honest_handoff_without_new_flags(self) -> None:
        from fmu.cua_runtime import MCP_TOOL_SCHEMA

        code_desc = MCP_TOOL_SCHEMA["inputSchema"]["properties"]["code"]["description"]
        self.assertIn("# ax_blind", code_desc)
        self.assertIn("app.ocr()", code_desc)
        self.assertIn("manual Skydive", code_desc)
        # No unrequested new top-level schema flags for skydive/handoff/blindspot
        props = set(MCP_TOOL_SCHEMA["inputSchema"]["properties"].keys())
        self.assertFalse(any("skydive" in p.lower() or "blind" in p.lower() for p in props))

        # Skill parity and honest handoff wording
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

        mac_skill = (ROOT / "skills" / "mac-background-use" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("# ax_blind", mac_skill)
        self.assertIn("AXIsProcessTrusted=false", mac_skill)
        self.assertIn("no CLI/MCP API", mac_skill)

    @unittest.skipUnless(sys.platform == "darwin", "macOS Swift compiler required")
    def test_swift_blindspot_classifier_stale_and_ambiguity_guards(self) -> None:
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

// 2. Pruned browser web area is NOT AX-blind
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: true, continuityMode: false)
    == .prunedBrowserWebArea
)

// 3. Electron / custom canvas with chrome-only titlebar is AX-blind
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .axBlind(reason: "window_chrome_only", chromeNodeCount: 4, contentNodeCount: 0)
)

// 4. Empty AX tree with axTrusted=true is AX-blind (empty_ax_tree)
precondition(
    classifyAXSurface(nodes: [], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .axBlind(reason: "empty_ax_tree", chromeNodeCount: 0, contentNodeCount: 0)
)

// 5. Healthy native app with body content node is healthy
let bodyBtn = NodeRecord(uid: "@a5", structKey: "k5", role: "button", label: "Export", value: "", enabled: true, x: 200, y: 300, w: 90, h: 32)
precondition(
    classifyAXSurface(nodes: chromeNodes + [bodyBtn], winFrame: winFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .healthy
)

// 6. Dialog with a wide "Close" button inside window body is healthy (not titlebar chrome)
let bodyClose = NodeRecord(uid: "@a6", structKey: "k6", role: "button", label: "Close", value: "", enabled: true, x: 400, y: 360, w: 96, h: 32)
precondition(
    classifyAXSurface(nodes: [bodyClose], winFrame: winFrame, winTitle: "Alert", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .healthy
)

// 7. Tiny window with chrome nodes is not misclassified as a large blind canvas
let tinyFrame = CGRect(x: 100, y: 100, width: 160, height: 100)
precondition(
    classifyAXSurface(nodes: chromeNodes, winFrame: tinyFrame, winTitle: "Canvas Studio", axTrusted: true, prunedBrowserWebArea: false, continuityMode: false)
    == .healthy
)

// 8. Stale OCR cache checks
let freshMeta = OCRSnapshotMeta(pid: 42, frame: winFrame, mutatedSinceCapture: false)
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveFrame: winFrame, hasRecords: true) == .fresh)
precondition(evaluateOCRCacheFreshness(meta: nil, currentPid: 42, liveFrame: winFrame, hasRecords: false) == .missing)
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 99, liveFrame: winFrame, hasRecords: true) == .stale(reason: "app_restarted"))
let mutatedMeta = OCRSnapshotMeta(pid: 42, frame: winFrame, mutatedSinceCapture: true)
precondition(evaluateOCRCacheFreshness(meta: mutatedMeta, currentPid: 42, liveFrame: winFrame, hasRecords: true) == .stale(reason: "mutated_since_ocr"))
let movedFrame = CGRect(x: 140, y: 100, width: 800, height: 600)
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveFrame: movedFrame, hasRecords: true) == .stale(reason: "window_frame_changed"))
precondition(evaluateOCRCacheFreshness(meta: freshMeta, currentPid: 42, liveFrame: .zero, hasRecords: true) == .stale(reason: "window_unavailable"))

// 9. Safe OCR matching: unambiguous exact, ambiguous exact, unique substring, ambiguous substring, out-of-bounds
let ocrRecs = [
    NodeRecord(uid: "@o1", structKey: "o1", role: "ocr", label: "Export Canvas", value: "", enabled: true, x: 140, y: 160, w: 160, h: 30),
    NodeRecord(uid: "@o2", structKey: "o2", role: "ocr", label: "Save", value: "", enabled: true, x: 140, y: 240, w: 80, h: 30),
    NodeRecord(uid: "@o3", structKey: "o3", role: "ocr", label: "Save", value: "", enabled: true, x: 340, y: 240, w: 80, h: 30),
    NodeRecord(uid: "@o4", structKey: "o4", role: "ocr", label: "Save Draft", value: "", enabled: true, x: 140, y: 310, w: 120, h: 30),
    NodeRecord(uid: "@o5", structKey: "o5", role: "ocr", label: "Delete Draft", value: "", enabled: true, x: 340, y: 310, w: 130, h: 30),
    NodeRecord(uid: "@o6", structKey: "o6", role: "ocr", label: "Offscreen", value: "", enabled: true, x: 1400, y: 900, w: 90, h: 30),
]
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Export Canvas", liveFrame: winFrame) == .matched(ocrRecs[0]))
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Export", liveFrame: winFrame) == .matched(ocrRecs[0]))
precondition(matchOCRTargetSafely(records: ocrRecs, uid: "@o1", name: nil, liveFrame: winFrame) == .matched(ocrRecs[0]))
if case .ambiguous(let q, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Save", liveFrame: winFrame) {
    precondition(q == "save" && m.count == 2)
} else {
    preconditionFailure("Expected ambiguous exact match for Save")
}
if case .ambiguous(let q, let m) = matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Draft", liveFrame: winFrame) {
    precondition(q == "draft" && m.count == 2)
} else {
    preconditionFailure("Expected ambiguous substring match for Draft")
}
precondition(matchOCRTargetSafely(records: ocrRecs, uid: "@o6", name: nil, liveFrame: winFrame) == .outOfBounds(ocrRecs[5]))
precondition(matchOCRTargetSafely(records: ocrRecs, uid: nil, name: "Missing", liveFrame: winFrame) == .notFound)

// 10. Structured recovery formatting and honest opt-in handoff
let noticeDenied = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: false)
precondition(noticeDenied.contains("screen_recording=denied") && noticeDenied.contains("no prompt triggered") && noticeDenied.contains("manual Skydive"))
let noticePerm = formatAXBlindNotice(reason: "window_chrome_only", chromeNodeCount: 3, contentNodeCount: 0, screenRecordingPermitted: true)
precondition(noticePerm.contains("screen_recording=permitted") && noticePerm.contains("app.ocr()") && noticePerm.contains("host computer-use tool if exposed"))

let errDenied = formatBlindSpotStepError(stepIndex: 1, op: "click", requestedTarget: "Export", blindReason: "window_chrome_only", chromeNodeCount: 3, cause: .screenRecordingDenied, ocrCount: 0)
precondition(errDenied.contains("Screen Recording denied") && errDenied.contains("no click/keystroke retried") && errDenied.contains("manual Skydive"))
let errNoText = formatBlindSpotStepError(stepIndex: 1, op: "click", requestedTarget: "Icon", blindReason: "window_chrome_only", chromeNodeCount: 3, cause: .visionNoText, ocrCount: 0)
precondition(errNoText.contains("0 text blocks") && errNoText.contains("app.screenshot()"))
let errAmbig = formatAmbiguousOCRError(stepIndex: 1, op: "click", query: "save", matches: [ocrRecs[1], ocrRecs[2]])
precondition(errAmbig.contains("@o2") && errAmbig.contains("@o3") && errAmbig.contains("no click/keystroke attempted"))
let errStale = formatStaleOCRTargetError(stepIndex: 2, op: "click", uid: "@o2", reason: "mutated_since_ocr")
precondition(errStale.contains("stale OCR target @o2") && errStale.contains("mutated_since_ocr") && errStale.contains("no click/keystroke attempted"))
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
                [str(canvas_bin), str(click_log)],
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
            try:
                # Wait for isolated daemon socket and both accessory fixture windows
                for _ in range(100):
                    if Path(sock_path).exists():
                        break
                    time.sleep(0.03)
                self.assertTrue(Path(sock_path).exists(), "Isolated fmu-ax daemon socket did not start")
                self.assertTrue(canvas_proc.stdout and canvas_proc.stdout.readline().startswith("READY "))
                self.assertTrue(orders_proc.stdout and orders_proc.stdout.readline().strip().isdigit())
                time.sleep(0.25)

                with BackgroundIntrusionGuard() as guard:
                    # 1. Normal AX app (OrdersFixture179): zero # ax_blind, zero [ocr: on ordinary read
                    orders_snap = _send_ax_json(sock_path, {"app": "OrdersFixture179", "diff": False})
                    self.assertIn('app="OrdersFixture179"', orders_snap)
                    self.assertIn("Ticket", orders_snap)
                    self.assertIn("Save", orders_snap)
                    self.assertNotIn("# ax_blind", orders_snap)
                    self.assertNotIn("[ocr:", orders_snap)

                    orders_diff = _send_ax_json(sock_path, {"app": "OrdersFixture179", "diff": True})
                    self.assertIn("= unchanged", orders_diff)
                    self.assertNotIn("# ax_blind", orders_diff)

                    # Missing target on healthy AX app must NOT trigger OCR capture
                    orders_miss = _send_ax_json(
                        sock_path,
                        {"app": "OrdersFixture179", "steps": [{"op": "click", "name": "NoSuchControl"}]},
                    )
                    self.assertIn("target not found (NoSuchControl)", orders_miss)
                    self.assertNotIn("[ocr:", orders_miss)
                    self.assertNotIn("# ocr_recovery", orders_miss)

                    # 2. Custom-canvas AX-blind app: ordinary read emits # ax_blind with ZERO OCR capture
                    canvas_snap = _send_ax_json(sock_path, {"app": "CanvasFixture179", "diff": False})
                    self.assertIn('app="CanvasFixture179"', canvas_snap)
                    self.assertIn('# ax_blind reason="window_chrome_only"', canvas_snap)
                    self.assertIn("content_els=0", canvas_snap)
                    self.assertNotIn("[ocr:", canvas_snap)
                    self.assertFalse(click_log.exists(), "Ordinary read must never click")

                    # 3. Explicit ocr=false opts out cleanly with structured recovery and 0 clicks
                    opt_out = _send_ax_json(
                        sock_path,
                        {
                            "app": "CanvasFixture179",
                            "ocr": False,
                            "steps": [{"op": "click", "name": "Export Canvas"}],
                        },
                    )
                    self.assertIn("with ocr=false", opt_out)
                    self.assertNotIn("[ocr:", opt_out)
                    self.assertFalse(click_log.exists())

                    if sr_permitted:
                        # 4. Ambiguous target ("Save" appears twice): fails safe with 0 clicks
                        ambig = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Save"}],
                            },
                        )
                        self.assertIn('ambiguous OCR target "save"', ambig)
                        self.assertIn("no click/keystroke attempted", ambig)
                        self.assertFalse(click_log.exists(), "Ambiguous OCR match must never post a click")

                        # 5. Unique target ("Export Canvas"): reuses fresh OCR cache from step 4 (no extra capture!)
                        rec_click = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Export Canvas"}],
                            },
                        )
                        self.assertNotIn("! errors:", rec_click)
                        self.assertIn('# ocr_recovery op=click target="Export Canvas"', rec_click)
                        self.assertIn("source=cached_window_ocr", rec_click)
                        time.sleep(0.1)
                        self.assertTrue(click_log.exists(), "Expected background click receipt on Export Canvas")
                        clicks = click_log.read_text(encoding="utf-8").strip().splitlines()
                        self.assertEqual(len(clicks), 1, f"Expected exactly 1 click (no retries), got: {clicks}")
                        _, cx1, cy1 = clicks[0].split()
                        self.assertTrue(30.0 <= float(cx1) <= 290.0 and 30.0 <= float(cy1) <= 95.0, f"Click 1 outside Export Canvas box: {clicks[0]}")

                        # 6. Stale @o1 click after mutating click without refreshing OCR is refused safely
                        stale_out = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "steps": [{"op": "click", "uid": "@o1"}],
                            },
                        )
                        self.assertIn("stale OCR target @o1 (mutated_since_ocr)", stale_out)
                        self.assertIn("no click/keystroke attempted", stale_out)
                        time.sleep(0.05)
                        self.assertEqual(
                            len(click_log.read_text(encoding="utf-8").strip().splitlines()),
                            1,
                            "Stale @oN target must not post any click",
                        )

                        # 7. Fresh single-pass Vision OCR recovery for named target after prior mutation
                        fresh_rec = _send_ax_json(
                            sock_path,
                            {
                                "app": "CanvasFixture179",
                                "steps": [{"op": "click", "name": "Canvas Ready"}],
                            },
                        )
                        self.assertNotIn("! errors:", fresh_rec)
                        self.assertIn('# ocr_recovery op=click target="Canvas Ready"', fresh_rec)
                        self.assertIn("source=vision_window_ocr", fresh_rec)
                        time.sleep(0.1)
                        clicks2 = click_log.read_text(encoding="utf-8").strip().splitlines()
                        self.assertEqual(len(clicks2), 2, f"Expected 2nd single click, got: {clicks2}")
                        _, cx2, cy2 = clicks2[1].split()
                        self.assertTrue(30.0 <= float(cx2) <= 290.0 and 195.0 <= float(cy2) <= 265.0, f"Click 2 outside Canvas Ready box: {clicks2[1]}")

                    # 7. Parallel safety: concurrent reads on OrdersFixture179 + CanvasFixture179
                    par_results: dict[str, str] = {}

                    def _worker(key: str, payload: dict[str, object]) -> None:
                        par_results[key] = _send_ax_json(sock_path, payload)

                    t1 = threading.Thread(
                        target=_worker,
                        args=("orders", {"app": "OrdersFixture179", "agent": "par-1", "diff": False}),
                    )
                    t2 = threading.Thread(
                        target=_worker,
                        args=("canvas", {"app": "CanvasFixture179", "agent": "par-2", "diff": False}),
                    )
                    t1.start()
                    t2.start()
                    t1.join(timeout=10)
                    t2.join(timeout=10)
                    self.assertIn('agent="par-1"', par_results["orders"])
                    self.assertNotIn("# ax_blind", par_results["orders"])
                    self.assertIn('agent="par-2"', par_results["canvas"])
                    self.assertIn('# ax_blind reason="window_chrome_only"', par_results["canvas"])

                    # 8. Stop safety: isolated stop file blocks further action immediately
                    stop_file.write_text('{"stopped": true}\n', encoding="utf-8")
                    stopped_out = _send_ax_json(
                        sock_path,
                        {
                            "app": "CanvasFixture179",
                            "steps": [{"op": "click", "name": "Export Canvas"}],
                        },
                    )
                    self.assertIn("[USER_STOPPED]", stopped_out)
                    stop_file.unlink(missing_ok=True)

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
