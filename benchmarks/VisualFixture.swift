// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import AppKit
import QuartzCore

// Draw the labels directly. No AX elements, notifications or focus requests.
final class Canvas: NSView {
    var status = "Pending"
    override func draw(_ dirtyRect: NSRect) {
        NSColor.white.setFill()
        bounds.fill()
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 26, weight: .medium),
            .foregroundColor: NSColor.black
        ]
        for (i, label) in ["Order details", "Delivery address", "Payment method",
                           status, "Customer service", "Return policy"].enumerated() {
            (label as NSString).draw(at: NSPoint(x: 80, y: 480 - i * 82), withAttributes: attrs)
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let path = CommandLine.arguments[1]
let log = FileHandle(forWritingAtPath: path)!
let window = NSWindow(contentRect: NSRect(x: 50, y: 60, width: 900, height: 560),
                      styleMask: [.titled], backing: .buffered, defer: false)
window.title = "Canvas"
let canvas = Canvas(frame: window.contentView!.bounds)
canvas.setAccessibilityElement(false)
window.contentView!.addSubview(canvas)
window.orderBack(nil)
window.displayIfNeeded()
func record(_ values: [String: Any]) {
    log.write(try! JSONSerialization.data(withJSONObject: values) + Data([10]))
}
DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) {
    record(["ready": window.windowNumber, "active": app.isActive, "key": window.isKeyWindow])
}
Timer.scheduledTimer(withTimeInterval: 0.005, repeats: true) { _ in
    guard FileManager.default.fileExists(atPath: path) else { app.terminate(nil); return }
    guard let next = try? String(contentsOfFile: path + ".next", encoding: .utf8),
          !next.isEmpty else { return }
    try! FileManager.default.removeItem(atPath: path + ".next")
    DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(250)) {
        canvas.status = next
        canvas.display()
        CATransaction.flush()
        record(["text": next, "render": DispatchTime.now().uptimeNanoseconds])
    }
}
app.run()
