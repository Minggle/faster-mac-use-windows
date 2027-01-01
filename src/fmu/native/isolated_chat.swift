// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import AppKit
import ApplicationServices
import CryptoKit

func attr(_ e: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    AXUIElementCopyAttributeValue(e, key as CFString, &value)
    return value
}

// Same background-window lookup as fmu_ax.swift, scoped to the verified Chrome PID.
@_silgen_name("_AXUIElementCreateWithRemoteToken")
func _AXUIElementCreateWithRemoteToken(_ data: CFData) -> Unmanaged<AXUIElement>?

func backgroundRoots(_ pid: pid_t) -> [AXUIElement] {
    let deadline = DispatchTime.now() + .milliseconds(150)
    var out: [AXUIElement] = []
    var token = Data(count: 20)
    token.replaceSubrange(0..<4, with: withUnsafeBytes(of: pid) { Data($0) })
    token.replaceSubrange(4..<8, with: withUnsafeBytes(of: Int32(0)) { Data($0) })
    token.replaceSubrange(8..<12, with: withUnsafeBytes(of: Int32(0x636f636f)) { Data($0) })
    for id in UInt64(1)...1500 {
        if DispatchTime.now() >= deadline { break }
        token.replaceSubrange(12..<20, with: withUnsafeBytes(of: id) { Data($0) })
        guard let el = _AXUIElementCreateWithRemoteToken(token as CFData)?.takeRetainedValue() else { continue }
        AXUIElementSetMessagingTimeout(el, 0.01)
        let role = attr(el, "AXRole") as? String
        // AppKit can expose background Chrome's top container as AXUnknown.
        // Only a unique web area with the attested origin can authorize any operation.
        if role == "AXWindow" || role == "AXUnknown" {
            AXUIElementSetMessagingTimeout(el, 0)
            out.append(el)
        }
    }
    return out
}

// Only the PID authenticated by the isolated owner. No application lookup by name or bundle.
struct Request: Decodable {
    let pid: Int32
    let id, target, origin, op, secret: String
    let frame, ref, draft, proof, match: String?

    func tag(_ fields: [String]) -> String {
        let mac = HMAC<SHA256>.authenticationCode(for: try! JSONEncoder().encode(fields),
                                                  using: SymmetricKey(data: Data(secret.utf8)))
        return mac.map { String(format: "%02x", $0) }.joined()
    }
}

func emit(_ value: [String: Any]) {
    FileHandle.standardOutput.write(try! JSONSerialization.data(withJSONObject: value) + Data([10]))
}

func refuse(_ reason: String = "unsafe_or_stale") -> Never {
    emit(["error": reason])
    exit(1)
}

func string(_ e: AXUIElement, _ name: String) -> String {
    attr(e, name) as? String ?? ""
}

func origin(_ url: URL) -> String {
    guard let scheme = url.scheme, let host = url.host, url.user == nil else { return "" }
    return "\(scheme)://\(host)" + (url.port.map { ":\($0)" } ?? "")
}

let labels = [
    "launcher": ["open chat", "open messenger", "open support chat", "open intercom messenger", "chat with us"],
    "history": ["view history", "chat history", "view conversations", "previous conversations", "messages", "see all conversations"],
    "send": ["send", "send message", "send a message"]
]
let composerLabels = ["message", "write a message", "type a message", "send a message", "your message", "message composer", "reply"]
let challenges = ["captcha", "challenges.cloudflare.com", "verify you are human", "verify you're human",
                  "security check", "checking your browser", "just a moment...", "人机验证", "验证您是真人",
                  "confirm you are human", "verify that you are human", "verify your identity", "security verification",
                  "are you a robot", "turnstile", "one-time code", "verification code"]

final class Frame {
    var fields: [String]
    var controls: [String: [AXUIElement]] = [:]
    var matched = false
    let embedded: Bool

    init(_ path: [String], _ embedded: Bool) {
        self.fields = path
        self.embedded = embedded
    }

    func one(_ kind: String) -> AXUIElement {
        guard let items = controls[kind], items.count == 1,
              attr(items[0], "AXEnabled") as? Bool == true else { refuse("control_unavailable") }
        return items[0]
    }
}

func scan(_ req: Request, _ windows: [AXUIElement]) -> [Frame] {
    var frames = [Frame]()
    var root: AXUIElement?
    var remaining = 5000
    func walk(_ el: AXUIElement, _ path: [String], _ current: Frame?, _ safe: Bool, _ depth: Int) {
        remaining -= 1
        guard remaining >= 0, depth <= 80, let role = attr(el, "AXRole") as? String else { refuse() }
        var frame = current, lineage = path, allowed = safe
        if role == "AXWebArea" {
            guard let url = attr(el, "AXURL") as? URL else { refuse() }
            if path.isEmpty {
                // AppKit may expose the same web area through both a window and its wrapper.
                if let root {
                    guard CFEqual(root, el) else { refuse("ambiguous_page") }
                    return
                }
                root = el
                guard origin(url) == req.origin else { refuse() }
            }
            if challenges.contains(where: url.absoluteString.lowercased().contains) { refuse("challenge") }
            lineage += [url.absoluteString, string(el, "ChromeAXNodeId")]
            frame = nil
            if origin(url) == (req.frame ?? req.origin) {
                let area = Frame([req.id, req.target] + lineage, !path.isEmpty)
                frames.append(area)
                frame = area
            }
            allowed = true
        }
        if !lineage.isEmpty {
            let title = string(el, "AXTitle"), desc = string(el, "AXDescription")
            let text = role == "AXStaticText" ? string(el, "AXValue") : ""
            let content = [title, desc, text].joined(separator: " ").lowercased()
            if challenges.contains(where: content.contains) || string(el, "AXSubrole") == "AXSecureTextField" {
                refuse("challenge")
            }
            if let frame {
                let node = string(el, "ChromeAXNodeId")
                frame.fields += [node, role, title, desc, text]
                if let match = req.match, text.contains(match) { frame.matched = true }
                let name = (title.isEmpty ? desc : title).lowercased()
                if role == "AXButton", let kind = labels.first(where: { $0.value.contains(name) })?.key {
                    guard !node.isEmpty, attr(el, "AXURL") == nil else { refuse() }
                    if allowed || kind == "send" { frame.controls[kind, default: []].append(el) }
                }
                if role == "AXTextArea" && !node.isEmpty {
                    let hint = name.isEmpty ? string(el, "AXPlaceholderValue").lowercased() : name
                    if composerLabels.contains(hint.trimmingCharacters(in: CharacterSet(charactersIn: ".… "))) {
                        frame.controls["composer", default: []].append(el)
                    }
                }
            }
            if role != "AXWebArea" {
                // A form can appear as AXGroup in Chrome. Unknown containers cannot authorize presses.
                let group = string(el, "AXRoleDescription").lowercased()
                allowed = allowed && role == "AXGroup" &&
                    ["group", "section", "region", "dialog", "main", "article", "navigation"].contains(group)
            }
        }
        var children: CFTypeRef?
        let status = AXUIElementCopyAttributeValue(el, "AXChildren" as CFString, &children)
        guard status == .success || status == .attributeUnsupported || status == .noValue else { refuse() }
        for child in children as? [AXUIElement] ?? [] {
            walk(child, lineage, frame, allowed, depth + 1)
        }
    }
    for window in windows { walk(window, [], nil, false, 0) }
    if root == nil { return [] }
    guard !frames.isEmpty else { refuse("frame_unavailable") }
    return frames
}

func selected(_ req: Request, _ frames: [Frame]) -> Frame {
    let matches = frames.filter { req.tag($0.fields) == req.ref }
    guard matches.count == 1 else { refuse() }
    return matches[0]
}

func proof(_ req: Request, _ frame: Frame) -> String {
    let composer = frame.one("composer")
    guard let value = attr(composer, "AXValue") as? String,
          value.utf8.elementsEqual(req.draft!.utf8) else { refuse("draft_mismatch") }
    _ = frame.one("send")
    return req.tag(["checked", req.ref!, value])
}

guard let line = readLine(), let req = try? JSONDecoder().decode(Request.self, from: Data(line.utf8)),
      AXIsProcessTrusted(), NSRunningApplication(processIdentifier: req.pid)?.bundleIdentifier == "com.google.Chrome"
else { refuse("access_unavailable") }
let app = AXUIElementCreateApplication(req.pid)
// Chrome installs the background web tree lazily. Wait only for its initial publication.
var observer: AXObserver?
if AXObserverCreate(req.pid, { _, _, _, _ in }, &observer) == .success, let observer {
    AXObserverAddNotification(observer, app, kAXFocusedUIElementChangedNotification as CFString, nil)
    CFRunLoopAddSource(CFRunLoopGetCurrent(), AXObserverGetRunLoopSource(observer), .defaultMode)
}
AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
_ = attr(app, "AXFocusedUIElement")
let deadline = DispatchTime.now() + .seconds(4)
var roots: [AXUIElement] = [], frames: [Frame] = []
repeat {
    roots = attr(app, "AXWindows") as? [AXUIElement] ?? []
    if roots.isEmpty { roots = backgroundRoots(req.pid) }
    frames = scan(req, roots)
    if !frames.isEmpty { break }
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.2))
} while DispatchTime.now() < deadline
guard !frames.isEmpty else { refuse("page_unavailable") }
if req.op == "inspect" {
    emit(["frames": frames.map { frame -> [String: Any] in
        ["ref": req.tag(frame.fields), "embedded": frame.embedded,
         "controls": frame.controls.mapValues { $0.count }, "matched": frame.matched]
    }])
    exit(0)
}
let frame = selected(req, frames)
if req.op == "check" {
    emit(["exact": true, "proof": proof(req, frame)])
    exit(0)
}
let kind = req.op == "fill" ? "composer" : req.op
let control = frame.one(kind)
if kind == "send" && proof(req, frame) != req.proof { refuse() }
emit(["ready": true])
guard readLine() == "go" else { exit(1) }
// Re-read the exact AX elements after the owner has re-attested the original page.
let live = selected(req, scan(req, roots))
guard CFEqual(control, live.one(kind)) else { refuse() }
switch kind {
case "composer":
    guard attr(control, "AXValue") as? String == "",
          AXUIElementSetAttributeValue(control, "AXValue" as CFString, req.draft! as CFString) == .success
    else { refuse("fill_failed") }
case "send", "launcher", "history":
    if kind == "send" && proof(req, live) != req.proof { refuse() }
    guard AXUIElementPerformAction(control, kAXPressAction as CFString) == .success else { refuse("press_uncertain") }
    if kind != "send" {
        // AXPress is asynchronous. Observe the first UI transition, never press again.
        let until = DispatchTime.now() + .seconds(3)
        repeat {
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.1))
            let updated = scan(req, roots)
            if !updated.isEmpty && !updated.contains(where: { req.tag($0.fields) == req.ref }) {
                emit(["performed": req.op])
                exit(0)
            }
        } while DispatchTime.now() < until
        refuse("press_uncertain")
    }
default: refuse()
}
emit(["performed": req.op])
