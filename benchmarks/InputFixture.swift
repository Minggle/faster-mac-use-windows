// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import AppKit

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let log = FileHandle(forWritingAtPath: CommandLine.arguments[1])!
func record(_ row: [String: Any]) {
    log.write(try! JSONSerialization.data(withJSONObject: row) + Data([10]))
}

// A real mouse target with a readable value and no AXPress implementation.
final class Probe: NSView {
    var total = 0
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    func received(_ event: NSEvent, down: Bool) {
        if down {
            total += 1
            setAccessibilityValue(String(total))
            NSAccessibility.post(element: self, notification: .valueChanged)
        }
        record(["window": event.windowNumber, "down": down, "button": event.buttonNumber,
                "count": event.clickCount, "shift": event.modifierFlags.contains(.shift),
                "tag": event.cgEvent?.getIntegerValueField(.eventSourceUserData) ?? 0,
                "key": window!.isKeyWindow, "active": app.isActive])
    }
    override func mouseDown(with event: NSEvent) { received(event, down: true) }
    override func mouseUp(with event: NSEvent) { received(event, down: false) }
    override func rightMouseDown(with event: NSEvent) { received(event, down: true) }
    override func rightMouseUp(with event: NSEvent) { received(event, down: false) }
    override func otherMouseDown(with event: NSEvent) { received(event, down: true) }
    override func otherMouseUp(with event: NSEvent) { received(event, down: false) }
}

let windows = ["Primary", "Secondary"].enumerated().map { index, title -> NSWindow in
    let window = NSWindow(contentRect: NSRect(x: 80 + index * 260, y: 100, width: 240, height: 100),
                          styleMask: [.titled], backing: .buffered, defer: false)
    window.title = title
    let probe = Probe(frame: NSRect(x: 30, y: 20, width: 180, height: 60))
    probe.setAccessibilityElement(true)
    probe.setAccessibilityRole(.staticText)
    probe.setAccessibilityLabel("Input probe")
    probe.setAccessibilityValue("0")
    window.contentView!.addSubview(probe)
    window.orderBack(nil)
    return window
}
DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
    record(["ready": windows.map { $0.windowNumber }, "active": app.isActive,
            "key": windows[1].isKeyWindow])
}
Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { _ in
    if !FileManager.default.fileExists(atPath: CommandLine.arguments[1]) { app.terminate(nil) }
}
app.run()
