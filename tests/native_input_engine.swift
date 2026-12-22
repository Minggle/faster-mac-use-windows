// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
// Compiled with the production helper. Only the final system event sink and pointer warp are replaced.
@_silgen_name("CGEventGetWindowLocation")
func windowPoint(_ event: CGEvent) -> CGPoint

var observed: [(CGEvent, pid_t?)] = []
func observe(_ event: CGEvent, _ pid: pid_t?) {
    precondition(event.getIntegerValueField(.eventSourceUserData) == 0x464D555F43554101)
    observed.append((event, pid))
    let point = event.type == .leftMouseUp ? event.location : .zero
    print("event", event.type.rawValue, pid ?? -1, Int(point.x), Int(point.y))
    fflush(stdout)
}

func layout(_ name: String) -> FMUKeyboardLayout.Table {
    let query = [kTISPropertyInputSourceID as String: "com.apple.keylayout." + name] as CFDictionary
    let sources = TISCreateInputSourceList(query, true).takeRetainedValue() as! [TISInputSource]
    return FMUKeyboardLayout.translate(sources.first!)
}

let held = HeldInputGuard.shared
let scenario = CommandLine.arguments[1]
let start = CGPoint(x: -520, y: 105)
switch scenario {
case "events":
    let source = FMUEventPoster.source!
    precondition(source.userData == FMU_EVENT_TAG && source.localEventsSuppressionInterval == 0)
    let token = SnapshotToken(windowId: 321, frame: CGRect(x: -600, y: 50, width: 300, height: 200), generation: 4)
    let click = MouseClick(button: "middle", clicks: 3, modifiers: ["ctrl", "opt"])!
    let result = postBackgroundClickToPid(42, window: token, x: -520, y: 105, click: click) { true }
    precondition(result == .success && observed.count == 6)
    for (index, pair) in observed.enumerated() {
        let (event, pid) = pair
        precondition(pid == 42 && event.location == start && windowPoint(event) == CGPoint(x: 80, y: 55))
        precondition(event.type == (index.isMultiple(of: 2) ? .otherMouseDown : .otherMouseUp))
        precondition(event.getIntegerValueField(.mouseEventButtonNumber) == 2)
        precondition(event.getIntegerValueField(.mouseEventClickState) == Int64(index / 2 + 1))
        precondition(event.flags == [.maskControl, .maskAlternate])
        for field: UInt32 in [51, 91, 92] {
            precondition(event.getIntegerValueField(CGEventField(rawValue: field)!) == 321)
        }
    }
    precondition(postKeyChordToPid(42, chord: "cmd+shift+F12"))
    precondition(observed.suffix(2).map { $0.0.type } == [.keyDown, .keyUp])
    precondition(observed.suffix(2).allSatisfy { $0.1 == 42 && $0.0.flags == [.maskCommand, .maskShift] })
    let scroll = FMUEventPoster.scroll(at: start, dx: 0, dy: 24)!
    precondition(scroll.location == start && scroll.getIntegerValueField(.eventSourceUserData) == FMU_EVENT_TAG)
    precondition(MouseClick(button: "left", clicks: 1, modifiers: ["misspelled"]) == nil)
    precondition(held.receipt == " released=[]")
case "layouts":
    let keyboard = FMUKeyboardLayout.shared
    let us = layout("US"), fr = layout("French"), de = layout("German")
    precondition(keyboard.chord("cmd+a", layout: fr)?.code == 12 && fr["q"]?.code == 0)
    precondition(de["y"]?.code == 6 && de["z"]?.code == 16)
    precondition(us["a"]?.code == 0 && us["q"]?.code == 12 && us["z"]?.code == 6)
    precondition(fr["1"]?.flags == .maskShift && us["1"]?.flags == [])
    precondition(keyboard.chord("cmd++", layout: us)?.flags == [.maskShift, .maskCommand])
    precondition(keyboard.chord("cmd+[", layout: de)?.flags == [.maskCommand, .maskAlternate])
    precondition(keyboard.chord("bad+a", layout: us) == nil)
    precondition(keyboard.chord("cmd+not-a-key") == nil)
    precondition(keyboard.character("\t")?.code == 48 && keyboard.character("\n")?.code == 36)
    precondition(keyboard.character(" ")?.code == 49)
    let names = (1...12).map { "f\($0)" } + ["home", "end", "pageup", "pagedown", "forwarddelete", "help",
                                               "[", "]", ";", "keypad0", "keypadenter"]
    let codes: [CGKeyCode] = [122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111,
                              115, 119, 116, 121, 117, 114, 33, 30, 41, 82, 76]
    precondition(names.compactMap { keyboard.chord($0, layout: us)?.code } == codes)
    print("Special 23/23, French a/q and German y/z 4/4")
case "stop", "exit", "signal":
    let down = FMUEventPoster.key(55, down: true, flags: .maskCommand, modifier: true)!
    let up = FMUEventPoster.key(55, down: false, modifier: true)!
    precondition(held.press("key:55", down: down, up: up))
    precondition(held.press("mouse:0", down: FMUEventPoster.mouse(.leftMouseDown, at: start)!,
                            up: FMUEventPoster.mouse(.leftMouseUp, at: start)!))
    precondition(held.drag(FMUEventPoster.mouse(.leftMouseDragged, at: CGPoint(x: 21, y: 37))!))
    precondition(held.press("key:2", down: FMUEventPoster.key(2, down: true)!,
                            up: FMUEventPoster.key(2, down: false)!, to: 42))
    if scenario == "signal" {
        print("ready")
        fflush(stdout)
        dispatchMain()
    }
    if scenario == "exit" { exit(0) }
    MenuBarController.shared.triggerStop()
    held.releaseAll()
    held.lift()
    precondition(!held.press("key:55", down: down, up: up))
    precondition(observed.count == 7 && observed.last!.0.flags.isEmpty)
    precondition(userStoppedErrorMessage.contains(#"released=["key:2","mouse:0","key:55"]"#))
    held.beginRequest()
    precondition(held.receipt == " released=[]")
default:
    fatalError("unknown scenario")
}
