// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
// A disposable AX target. Only this app can write its own receipt.
import AppKit

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let window = NSWindow(contentRect: NSRect(x: 120, y: 120, width: 310, height: 100),
                      styleMask: [.titled], backing: .buffered, defer: false)
let field = NSTextField(frame: NSRect(x: 18, y: 38, width: 150, height: 24))
field.placeholderString = "Ticket"
field.setAccessibilityLabel("Ticket")
let receipt = URL(fileURLWithPath: CommandLine.arguments[1])
final class SaveAction: NSObject {
    @objc func save() {
        try! field.stringValue.write(to: receipt, atomically: true, encoding: .utf8)
        field.stringValue = ""
    }
}
let action = SaveAction()
let button = NSButton(title: "Save", target: action, action: #selector(SaveAction.save))
button.frame = NSRect(x: 184, y: 32, width: 100, height: 34)
window.title = "Order receipt"
window.contentView!.addSubview(field)
window.contentView!.addSubview(button)
window.orderBack(nil)
DispatchQueue.main.async {
    #if SELF_TEST
    field.stringValue = "T42"
    button.performClick(nil)
    app.terminate(nil)
    #else
    print(window.windowNumber)
    fflush(stdout)
    #endif
}
app.run()
