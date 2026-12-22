// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
// A foreground test application. Report counts only, never clipboard or keyboard contents.
import AppKit

let app = NSApplication.shared
let workspace = NSWorkspace.shared
let previous = workspace.frontmostApplication
app.setActivationPolicy(.regular)
let window = NSWindow(contentRect: NSRect(x: 100, y: 100, width: 440, height: 105),
                      styleMask: [.titled], backing: .buffered, defer: false)
window.title = "FMU background benchmark • click here to stop"
window.center()

final class TypingView: NSView {
    override var acceptsFirstResponder: Bool { true }
    var delivered = 0
    override func keyDown(with event: NSEvent) {
        if event === pending { delivered += 1 }
    }
}
let view = TypingView(frame: window.contentView!.bounds)
let label = NSTextField(labelWithString: "Checking input delivery in this window only…")
label.frame = NSRect(x: 32, y: 32, width: 385, height: 32)
view.addSubview(label)
window.contentView = view
window.makeFirstResponder(view)
window.makeKeyAndOrderFront(nil)
app.activate(ignoringOtherApps: true)

var pending: NSEvent?
var armed = false, interrupted = false, initialSpace = false
var flags = Set<String>()
var first = CGPoint.zero
var clipboard = 0, samples = 0, typed = 0
var drift = 0.0
var above = Set<Int>()
var missing = Set<String>()
var setupInputs = 0

func signal(_ name: String) {
    if armed { flags.insert(name) }
}

func watch(_ center: NotificationCenter, _ event: Notification.Name, _ name: String) {
    _ = center.addObserver(forName: event, object: nil, queue: .main) { _ in signal(name) }
}
watch(.default, NSWindow.didResignKeyNotification, "key_focus")
watch(.default, NSWindow.willBeginSheetNotification, "dialog")
watch(.default, NSApplication.didResignActiveNotification, "activation")
watch(workspace.notificationCenter, NSWorkspace.didActivateApplicationNotification, "activation")
watch(workspace.notificationCenter, NSWorkspace.activeSpaceDidChangeNotification, "space")
let monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .leftMouseDown, .rightMouseDown,
                                                         .otherMouseDown, .scrollWheel]) { event in
    if event !== pending {
        signal("input")
        if !armed { setupInputs += 1 }
        // Chrome setup can synthesize a click to restore focus. Report it separately.
        let human = CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: .leftMouseDown)
        if event.type != .leftMouseDown || human < 0.25 { interrupted = true }
    }
    return event
}

// Core Graphics returns front-to-back order. Inspect geometry and IDs only.
func overlapping() -> Set<Int>? {
    guard let rows = CGWindowListCopyWindowInfo(.optionOnScreenOnly, kCGNullWindowID)
            as? [[String: Any]],
          let index = rows.firstIndex(where: { $0[kCGWindowNumber as String] as? Int == window.windowNumber })
    else { return nil }
    func bounds(_ row: [String: Any]) -> CGRect? {
        guard let data = row[kCGWindowBounds as String] as? NSDictionary else { return nil }
        return CGRect(dictionaryRepresentation: data)
    }
    guard let rect = bounds(rows[index]) else { return nil }
    var ids = Set<Int>()
    for row in rows.prefix(index) where row[kCGWindowLayer as String] as? Int == 0 {
        guard let box = bounds(row), let id = row[kCGWindowNumber as String] as? Int else { return nil }
        if box.intersects(rect) { ids.insert(id) }
    }
    return ids
}

func sample() {
    guard armed else { return }
    samples += 1
    if !app.isActive || workspace.frontmostApplication?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
        signal("activation")
    }
    if !window.isKeyWindow || window.firstResponder !== view { signal("key_focus") }
    if window.attachedSheet != nil || app.modalWindow != nil ||
        app.windows.contains(where: { $0 is NSPanel && $0.isVisible }) { signal("dialog") }
    if NSPasteboard.general.changeCount != clipboard { signal("clipboard") }
    if window.isOnActiveSpace != initialSpace { signal("space") }
    if let pt = CGEvent(source: nil)?.location {
        drift = max(drift, hypot(pt.x - first.x, pt.y - first.y))
        if drift > 1 { signal("pointer") }
    } else { missing.insert("pointer") }
    if let windows = overlapping() {
        if !windows.isSubset(of: above) { signal("raise") }
    } else { missing.insert("raise") }

    // This canary cannot leave the app. A wrong key window or responder loses it.
    pending = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [],
                               timestamp: ProcessInfo.processInfo.systemUptime,
                               windowNumber: window.windowNumber, context: nil,
                               characters: "a", charactersIgnoringModifiers: "a",
                               isARepeat: false, keyCode: 0)
    if let event = pending, let key = app.keyWindow {
        typed += 1
        key.sendEvent(event)
        if typed != view.delivered { signal("input") }
    } else { signal("input") }
    pending = nil
}

func reply(_ values: [String: Any]) {
    print(String(data: try! JSONSerialization.data(withJSONObject: values), encoding: .utf8)!)
    fflush(stdout)
}
func command(_ line: String) {
    switch line {
    case "foreground":
        if !interrupted && (!app.isActive || !window.isKeyWindow) {
            window.makeKeyAndOrderFront(nil)
            app.activate(ignoringOtherApps: true)
            reply(["restored":true])
        } else { reply(["restored":false]) }
    case "start":
        guard !interrupted, window.isKeyWindow, app.isActive, window.firstResponder === view,
              let pt = CGEvent(source: nil)?.location, let ids = overlapping() else {
            reply(["error": "sentinel unavailable (key=\(window.isKeyWindow) active=\(app.isActive) input=\(interrupted) responder=\(window.firstResponder === view))"])
            return
        }
        above = ids
        initialSpace = window.isOnActiveSpace
        first = pt
        clipboard = NSPasteboard.general.changeCount
        samples = 0; typed = 0; view.delivered = 0; drift = 0
        flags.removeAll(); missing.removeAll()
        armed = true
        sample()
        reply(["ready": true, "setup_inputs": setupInputs])
        setupInputs = 0
    case "stop":
        sample()
        armed = false
        var signals = [String: Any]()
        for key in ["pointer", "key_focus", "raise", "input", "clipboard", "space", "dialog", "activation"] {
            if missing.contains(key) { signals[key] = NSNull() }
            else { signals[key] = flags.contains(key) }
        }
        reply(["signals": signals, "samples": samples, "canaries": view.delivered,
               "drift": drift, "interrupted": interrupted])
    default:
        if app.isActive { previous?.activate(options: []) }
        app.terminate(nil)
    }
}
let timer = Timer.scheduledTimer(withTimeInterval: 0.02, repeats: true) { _ in sample() }
DispatchQueue.global().async {
    while let line = readLine() { DispatchQueue.main.sync { command(line) } }
    DispatchQueue.main.async { command("quit") }
}
app.run()
