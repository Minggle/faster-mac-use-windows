// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

// AX refs provide identity only. All attributes and actions are in memory.
let pid: pid_t = 999999
let root = AXUIElementCreateApplication(pid)
let frame = CGRect(x: -600, y: 50, width: 400, height: 240)
var windowID: CGWindowID = 42
var attrs: [UInt: FastAXAttrs] = [CFHash(root): FastAXAttrs(role: "window", title: "Doc", x: -600, y: 50, w: 400, h: 240)]
var children: [UInt: [AXUIElement]] = [:]
var actions: [UInt: [String]] = [:]
var windows: [AXUIElement]? = [root]
var probes = 0
var lazy = false
var waits: [Int] = []
var onWait: () -> Void = {}
var posted = 0
var writes = 0
var fixtureBounds: CGRect? = frame
var hid: [String] = []

func node(_ role: String, _ label: String, _ action: String? = nil, parent: AXUIElement = root) -> AXUIElement {
    let el = AXUIElementCreateApplication(pid - Int32(attrs.count))
    attrs[CFHash(el)] = FastAXAttrs(role: role, desc: label, x: -570, y: 80, w: 40, h: 20)
    children[CFHash(parent), default: []].append(el)
    actions[CFHash(el)] = action.map { [$0] } ?? []
    return el
}

func AXIsProcessTrusted() -> Bool { true }
var preflights = 0
func CGPreflightScreenCaptureAccess() -> Bool { preflights += 1; return true }
func findApp(nameOrBundle: String, launchIfNeeded: Bool = true) -> TargetApp? { TargetApp(pid: pid, name: nameOrBundle) }
func isProcessAndAXAlive(_ pid: pid_t) -> Bool { true }
func isWindowMain(_ pid: pid_t, _ window: AXUIElement) -> Bool { true }
func ensureAXObserver(_ pid: pid_t, appElement: AXUIElement) {}
func _AXUIElementGetWindow(_ el: AXUIElement, _ id: inout CGWindowID) -> AXError { id = windowID; return .success }
func _AXUIElementCreateWithRemoteToken(_ data: CFData) -> Unmanaged<AXUIElement>? {
    probes += 1
    Thread.sleep(forTimeInterval: 0.004)
    return nil
}
func axString(_ el: AXUIElement, _ name: String) -> String {
    if name == kAXRoleAttribute { return "AX" + readBatchedAttrs(el).role.capitalized }
    if name == kAXSubroleAttribute { return readBatchedAttrs(el).subrole }
    return name == kAXTitleAttribute ? readBatchedAttrs(el).title : ""
}
func axChildren(_ el: AXUIElement) -> [AXUIElement] { children[CFHash(el)] ?? [] }
var attachedSheets: [AXUIElement] = []
func modalChildren(_ root: AXUIElement) -> (children: [AXUIElement], sheets: [AXUIElement]) {
    (axChildren(root), attachedSheets)
}
var treeReads = 0
func readBatchedAttrs(_ el: AXUIElement, children: Bool = false, click: Bool = false) -> FastAXAttrs {
    var out = attrs[CFHash(el)] ?? FastAXAttrs()
    if children {
        if CFEqual(el, root) { treeReads += 1 }
        out.children = axChildren(el)
    }
    return out
}
func AXUIElementCopyAttributeValue(_ el: AXUIElement, _ key: CFString, _ value: inout CFTypeRef?) -> AXError {
    guard key as String == kAXWindowsAttribute, let windows else { return .attributeUnsupported }
    value = windows as CFArray
    return .success
}
func AXUIElementSetAttributeValue(_ el: AXUIElement, _ key: CFString, _ value: CFTypeRef) -> AXError {
    writes += 1
    return lazy ? .success : .attributeUnsupported
}
func AXUIElementCopyActionNames(_ el: AXUIElement, _ result: inout CFArray?) -> AXError {
    result = actions[CFHash(el)] as CFArray?
    return .success
}
var pressCount = 0
func AXUIElementPerformAction(_ el: AXUIElement, _ action: CFString) -> AXError {
    guard actions[CFHash(el)]?.contains(action as String) == true else { return .actionUnsupported }
    pressCount += 1
    if scenario.hasPrefix("modal"), pressCount == 2 {
        let sheet = node("sheet", "Session expired")
        if scenario == "modalAttached" {
            children[CFHash(root)]?.removeLast()
            attachedSheets.append(sheet)
        } else if scenario == "modalDialog" {
            attrs[CFHash(sheet)]?.role = "window"
            attrs[CFHash(sheet)]?.subrole = "AXSystemDialog"
            children[CFHash(root)]?.removeLast()
            windows?.append(sheet)
        }
        _ = node("button", "Sign in again", kAXPressAction, parent: sheet)
    }
    return .success
}
func AXUIElementCopyElementAtPosition(_ el: AXUIElement, _ x: Float, _ y: Float, _ result: inout AXUIElement?) -> AXError {
    .noValue
}
func interruptibleSleep(ms: Int) -> Bool { waits.append(ms); onWait(); return true }
func handleControlRequest(_ request: BatchRequest) -> String? { nil }
struct MenuBarController {
    static let shared = MenuBarController()
    func checkStopped() -> Bool { false }
    func beginWork(surface: String, target: String, op: String, stepCount: Int = 0, agent: String = "default") {}
    func endWork(surface: String, target: String, op: String, agent: String = "default", stepCount: Int = 0, forceIdle: Bool = false) {}
    func updateAppWindowPreview(pid: pid_t, windowID: CGWindowID, appName: String, winTitle: String, winRect: CGRect,
                                nodes: [NodeRecord], cursor: VirtualCursorState?, forceCapture: Bool = false, agent: String = "default") {}
    func updateWorkOp(_ op: String, agent: String = "default") {}
    func updateAppCursorOnly(cursor: VirtualCursorState?, op: String, agent: String = "default") {}
}
var captured: [CGEvent] = []
func fixturePost(_ event: CGEvent, to destination: pid_t) {
    precondition(destination == pid)
    precondition(event.getIntegerValueField(.eventSourceUserData) == FMU_EVENT_TAG)
    precondition(event.getIntegerValueField(CGEventField(rawValue: 91)!) == Int64(windowID))
    precondition(event.getIntegerValueField(CGEventField(rawValue: 92)!) == Int64(windowID))
    captured.append(event)
    posted += 1
}
struct ContinuityHIDSession {
    init(app: TargetApp, rootWin: AXUIElement, reportedOrigin: (x: Int, y: Int)) { hid.append("init") }
    func drag(fromX: Int, fromY: Int, toX: Int, toY: Int, durationMs: Int) { hid.append("drag") }
    func longPress(x: Int, y: Int, durationMs: Int) { hid.append("hold") }
    func click(x: Int, y: Int) { fatalError() }
    func scroll(x: Int, y: Int, dx: Int, dy: Int) { fatalError() }
    func keyChord(_ chord: String) { fatalError() }
    func typeText(_ text: String) { fatalError() }
    func restore() { hid.append("restore") }
}

var enumerations = 0
var captures = 0
var failCapture = false
var color: CGFloat = 0
var passes: [Bool] = []
var hitLevel: Bool? = true
var windowQueries = 0
func quartzWindowInfo(pid: pid_t, windowID: CGWindowID) -> (onscreen: Bool, bounds: CGRect?) {
    windowQueries += 1
    return (fixtureBounds != nil, fixtureBounds)
}
struct SCWindow {
    struct Owner { let processID: pid_t }
    let owningApplication: Owner? = Owner(processID: pid)
    let windowID: CGWindowID
    let frame: CGRect
    let isOnScreen = true
}
struct SCShareableContent {
    static func getExcludingDesktopWindows(_ exclude: Bool, onScreenWindowsOnly: Bool,
                                           completion: (Self?, Error?) -> Void) {
        completion(Self(windows: [SCWindow(windowID: windowID, frame: frame)]), nil)
    }
    let windows: [SCWindow]
    static func excludingDesktopWindows(_ exclude: Bool, onScreenWindowsOnly: Bool) async throws -> Self {
        enumerations += 1
        return Self(windows: [SCWindow(windowID: windowID, frame: frame)])
    }
}
struct SCContentFilter {
    let desktopIndependentWindow: SCWindow
    let pointPixelScale = 2
}
protocol SCStreamOutput {}
protocol SCStreamDelegate {}
final class SCStream {
    static var fps: [CGWindowID: Int32] = [:]
    static var failures: [Int] = []
    static var starts: [Double] = []
    let id: CGWindowID
    init(filter: SCContentFilter, configuration: SCStreamConfiguration, delegate: SCStreamDelegate) {
        id = filter.desktopIndependentWindow.windowID
        Self.fps[id] = configuration.minimumFrameInterval.timescale
    }
    func addStreamOutput(_ output: SCStreamOutput, type: SCStreamOutputType, sampleHandlerQueue: DispatchQueue) throws {}
    func startCapture(completionHandler: (Error?) -> Void) {
        Self.starts.append(visualClock())
        let error = Self.failures.isEmpty ? nil : NSError(
            domain: "com.apple.ScreenCaptureKit.SCStreamErrorDomain", code: Self.failures.removeFirst())
        completionHandler(error)
    }
    func stopCapture(completionHandler: ((Error?) -> Void)?) {
        Self.fps[id] = nil
        completionHandler?(nil)
    }
    func updateConfiguration(_ configuration: SCStreamConfiguration, completionHandler: (Error?) -> Void) {
        Self.fps[id] = configuration.minimumFrameInterval.timescale
        completionHandler(nil)
    }
}
enum SCScreenshotManager {
    struct Shot { let imageBuffer: CVPixelBuffer? }
    static var polls = 0
    static var changeAt = Int.max
    static func buffer(_ fill: Int32) -> CVPixelBuffer {
        var result: CVPixelBuffer?
        precondition(CVPixelBufferCreate(nil, 800, 480, kCVPixelFormatType_32BGRA, nil, &result) == 0)
        let buffer = result!
        CVPixelBufferLockBaseAddress(buffer, [])
        memset(CVPixelBufferGetBaseAddress(buffer), fill, CVPixelBufferGetBytesPerRow(buffer) * 480)
        CVPixelBufferUnlockBaseAddress(buffer, [])
        return buffer
    }
    static func captureSampleBuffer(contentFilter: SCContentFilter, configuration: SCStreamConfiguration,
                                    completionHandler: (Shot?, Error?) -> Void) {
        if polls == 0 && scenario == "coldWait" { precondition(SCStream.starts.isEmpty) }
        polls += 1
        completionHandler(Shot(imageBuffer: buffer(polls >= changeAt ? 255 : 0)), nil)
    }
    static func captureImage(contentFilter: SCContentFilter, configuration: SCStreamConfiguration) async throws -> CGImage {
        captures += 1
        if scenario == "published" && captures == 2 {
            EngineState.shared.pidMutationSeq[pid, default: 0] += 1
        }
        if failCapture { failCapture = false; throw CocoaError(.fileReadUnknown) }
        let ctx = CGContext(data: nil, width: configuration.width, height: configuration.height,
                            bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        ctx.setFillColor(gray: color, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: configuration.width, height: configuration.height))
        return ctx.makeImage()!
    }
}
func recognizeText(_ image: CGImage, accurate: Bool) -> [(text: String, box: CGRect)] {
    passes.append(accurate)
    if scenario == "recheck" {
        EngineState.shared.pidMutationSeq[pid, default: 0] += 1
        if passes.count == 2 { color = 1 }
        return [("Save As", CGRect(x: 0.1, y: 0.5, width: 0.2, height: 0.2))]
    }
    if ["ring", "published"].contains(scenario) {
        return [("Label", CGRect(x: 0.1, y: 0.5, width: 0.2, height: 0.2))]
    }
    precondition(image.width == 200 && image.height == 80)
    return accurate == hitLevel ? [("Save", CGRect(x: 0.1, y: 0.5, width: 0.2, height: 0.5))] : []
}

func run(_ options: [String: Any] = [:]) -> String {
    let request = options.merging(["app": "Fixture", "ocr": false, "settle": false]) { current, _ in current }
    let data = try! JSONSerialization.data(withJSONObject: request)
    return executeRequest(try! JSONDecoder().decode(BatchRequest.self, from: data))
}

let scenario = CommandLine.arguments[1]
switch scenario {
case "annotations", "preview":
    NSApplication.shared.setActivationPolicy(.accessory)
    let controller = FMUAnnotationController.shared
    let save = node("button", "Save", kAXPressAction)
    attrs[CFHash(root)]?.x = 100
    attrs[CFHash(save)]?.x = 130
    fixtureBounds = CGRect(x: 100, y: 50, width: 400, height: 240)
    let initial = run(["full": true])
    precondition(initial.contains("@a1 button"), initial)
    let before = writes
    if scenario == "preview" {
        let steps: [[String: Any]] = [
            ["op": "click", "uid": "@a1"], ["op": "fill", "name": "Save", "value": "secret"],
            ["op": "longPress", "selector": "Save", "allowForegroundFallback": true],
            ["op": "click", "rx": 0.5, "ry": 0.5], ["op": "click", "x": 160, "y": 80],
            ["op": "key", "key": "escape"], ["op": "click", "uid": "@a99", "name": "Save"],
            ["op": "screenshot", "value": "unexpected.png"], ["op": "click", "x": -800, "y": 42]
        ]
        let out = run(["dryRun": true, "steps": steps, "ttlMs": 0])
        precondition(out.hasPrefix("# dry_run resolved=5/9"), out)
        precondition(out.contains("box=[130,80,40,20] @a1 button Save") && !out.contains("secret"), out)
        precondition(controller.marks.compactMap { $0.spec.step } == [1,2,3,4,5])
        precondition(!FileManager.default.fileExists(atPath: "unexpected.png"))
        precondition(pressCount == 0 && posted == 0 && writes == before && hid.isEmpty && captures == 0)
        precondition(EngineState.shared.agentCursors.isEmpty)
        let state = EngineState.shared
        let key = state.snapshots.keys.first!
        let token = state.snapshots[key]!.ax!.token
        let rec = NodeRecord(uid: "@o7", structKey: "", role: "text", label: "Print", value: "",
                             enabled: true, x: 170, y: 100, w: 50, h: 15)
        state.snapshots[key]?.ocr = OCRSnapshot(token: token, records: [rec])
        let request: [String: Any] = ["dryRun": true, "previewSteps": [["click": "@ocr7"], ["click": "@o7"]]]
        let ocr = run(request)
        precondition(ocr.contains("resolved=2/2") && ocr.contains("box=[170,100,50,15]"), ocr)
        state.pidMutationSeq[pid, default: 0] += 1
        precondition(run(request).contains("resolved=0/2") && controller.marks.isEmpty)
        precondition(pressCount == 0 && posted == 0 && writes == before && hid.isEmpty && captures == 0)
    } else {
        let items: [[String: Any]] = ["box","circle","arrow","step","label","card"].map {
            ["kind": $0, "id": $0, "target": ["uid": "@a1"], "step": 5, "text": "Choose Save", "ttlMs": 0]
        }
        let out = run(["annotate": items])
        precondition(out.contains("resolved=6/6"), out)
        precondition(controller.panels.count == NSScreen.screens.count && !controller.panels.isEmpty)
        for panel in controller.panels {
            precondition(panel.ignoresMouseEvents && panel.sharingType == .none && !panel.canBecomeKey &&
                         !panel.canBecomeMain && panel.isFloatingPanel && panel.becomesKeyOnlyIfNeeded)
        }
        precondition(controller.panels.contains { $0.isVisible })
        let token = SnapshotToken(windowId: windowID, frame: fixtureBounds!, generation: 0)
        let ctx = CGContext(data: nil, width: 400, height: 240, bitsPerComponent: 8, bytesPerRow: 0,
                            space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        let cap = WindowCapture(image: ctx.makeImage()!, token: token)
        precondition(controller.screenshot(cap, pid: pid) === cap.image)
        precondition(run(["clearAnnotations": ["box", "step"]]).contains("cleared=2"))
        precondition(controller.marks.count == 4)
        precondition(run(["annotate": [items.last!], "includeInCapture": true]).contains("resolved=1/1"))
        let copy = controller.screenshot(cap, pid: pid)
        precondition(copy.dataProvider!.data! as Data != cap.image.dataProvider!.data! as Data)
        precondition(controller.marks.count == 4 && run(["agent":"other", "clearAnnotations": true]).contains("cleared=0"))
        fixtureBounds = fixtureBounds!.offsetBy(dx: 84, dy: 33)
        controller.tick()
        precondition(controller.marks.allSatisfy { $0.box.origin == CGPoint(x: 214, y: 113) })
        fixtureBounds = nil
        controller.tick()
        precondition(controller.marks.isEmpty && controller.panels.allSatisfy { !$0.isVisible })
        precondition(controller.timer == nil)
        precondition(run(["annotate": items]).contains("window unavailable"))
    }
case "duplicateLabels":
    NSApplication.shared.setActivationPolicy(.accessory)
    let controller = FMUAnnotationController.shared
    attrs[CFHash(root)]?.x = 100
    fixtureBounds = CGRect(x: 100, y: 50, width: 400, height: 240)
    let saveBtn = node("button", "", kAXPressAction)
    attrs[CFHash(saveBtn)]?.title = "Save draft"
    attrs[CFHash(saveBtn)]?.x = 120
    let cancelBtn = node("button", "", kAXPressAction)
    attrs[CFHash(cancelBtn)]?.title = "Cancel"
    attrs[CFHash(cancelBtn)]?.x = 170
    let iconBtn = node("button", "Settings", kAXPressAction)
    attrs[CFHash(iconBtn)]?.title = ""
    attrs[CFHash(iconBtn)]?.x = 220
    let blankInput = node("textfield", "Description")
    attrs[CFHash(blankInput)]?.title = ""
    attrs[CFHash(blankInput)]?.value = ""
    attrs[CFHash(blankInput)]?.x = 270
    let heading = node("statictext", "")
    attrs[CFHash(heading)]?.value = "Order details"
    attrs[CFHash(heading)]?.x = 320
    _ = run(["full": true])
    let guideOut = run(["dryRun": true, "ttlMs": 0, "previewSteps": [
        ["uid": "@a1", "caption": "Save draft"],
        ["uid": "@a2", "caption": "  cancel  "],
        ["uid": "@a3", "caption": "Settings"],
        ["uid": "@a4", "caption": "Description"],
        ["uid": "@a1", "caption": "Confirm before sending"],
        ["uid": "@a5", "caption": "Order details"],
    ]])
    precondition(guideOut.hasPrefix("# dry_run resolved=6/6"), guideOut)
    precondition(controller.marks.map(\.spec.text) == [nil, nil, "Settings", "Description", "Confirm before sending", nil],
                 "unexpected texts: \(controller.marks.map(\.spec.text))")
    precondition(controller.marks.compactMap(\.spec.step) == [1, 2, 3, 4, 5, 6])
    // Explicit card preserves text; numbered step suppresses duplicate.
    let cardOut = run(["annotate": [
        ["kind": "card", "id": "c1", "target": ["uid": "@a1"], "text": "Save draft", "ttlMs": 0],
        ["kind": "label", "id": "l1", "target": ["uid": "@a2"], "text": "Cancel", "ttlMs": 0],
    ]])
    precondition(cardOut.hasPrefix("# annotations resolved=2/2"), cardOut)
    let byId = Dictionary(uniqueKeysWithValues: controller.marks.map { ($0.id, $0.spec.text) })
    precondition(byId["c1"] == "Save draft" && byId["l1"] == "Cancel", "unexpected card/label texts: \(byId)")
    _ = controller.clear()
case "restart":
    _ = node("button", "Press", kAXPressAction)
    EngineState.shared.appPidByKey["fixture"] = pid - 1
    let output = run(["steps": [["op":"click", "uid":"@a77"], ["op":"click", "name":"Press"]]])
    precondition(output.contains("reason=\"stale_target\"") && pressCount == 0, output)
    precondition(!run(["steps": [["op":"click", "name":"Press"]]]).contains("! errors") && pressCount == 1)
case "modal", "modalOff", "modalInside", "modalDialog", "modalAttached":
    _ = node("button", "Outside", kAXPressAction)
    let click = ["op": "click", "name": "Outside"]
    let last = scenario == "modalInside" ? ["op": "click", "name": "Sign in again"] : click
    let output = run(["steps": [click, click, last], "abortOnModal": scenario != "modalOff"])
    if scenario == "modalOff" || scenario == "modalInside" {
        precondition(pressCount == 3 && !output.contains("replan_needed") && !output.contains("! errors:"), output)
    } else {
        precondition(pressCount == 2 && output.contains("# replan_needed at_step=3/3 completed=2"), output)
        precondition(output.contains("+ @a") && output.contains("Sign in again"), output)
    }
case "verifyPixels":
    _ = node("button", "Inside")
    let clip = ["x": 20, "y": 10, "w": 100, "h": 40]
    let read: [String: Any] = ["observe": "verify", "clip": clip, "expect": ["ocrText": "Save", "timeoutMs": 0]]
    let receipt = run(read)
    precondition(receipt.hasPrefix("# verified ok=true matched=ocrText"), receipt)
    hitLevel = nil
    let absent = run(["observe": "verify", "clip": clip, "expect": ["ocrText": "Inside", "timeoutMs": 0]])
    precondition(absent.contains("ok=false missing=ocrText"), absent)
    onWait = { color = 1 }
    let changed = run(["observe": "verify", "steps": [["op": "wait", "ms": 5]],
                       "expect": ["visualChange": true, "timeoutMs": 0]])
    precondition(changed.hasPrefix("# verified ok=true matched=visualChange"), changed)
case "verifyOnce":
    _ = node("button", "Saved", kAXPressAction)
    let click = ["op": "click", "name": "Saved"]
    let spec = ["axLabel": "Saved", "timeoutMs": 0] as [String: Any]
    let output = run(["steps": [click], "expect": spec, "observe": "verify"])
    precondition(output.hasPrefix("# verified ok=true matched=axLabel") && waits.isEmpty, output)
    precondition(treeReads == 2, "initial and expect only: \(treeReads)")
    let bad = ["op": "click", "name": "Saved", "expect": ["axLabel": "Missing", "timeoutMs": 0]] as [String: Any]
    let failure = run(["steps": [bad, click], "observe": "verify"])
    precondition(failure.contains("ok=false missing=axLabel") && pressCount == 2, failure)
case "coldWait", "retry", "fallback":
    if scenario == "retry" { SCStream.failures = [-3821, -3808] }
    if scenario == "fallback" { SCStream.failures = Array(repeating: -3821, count: 8) }
    SCScreenshotManager.changeAt = scenario == "coldWait" ? 2 : (scenario == "retry" ? 9 : 23)
    let output = run(["steps": [["op": "waitForVisualChange", "timeoutMs": 5000]]])
    precondition(output.contains("# visual_change seq=2") && !output.contains("! errors:"), output)
    let starts = SCStream.starts
    precondition(starts.count == (scenario == "coldWait" ? 1 : (scenario == "retry" ? 3 : 4)))
    for (i, delay) in [0.05, 0.15, 0.45].prefix(starts.count - 1).enumerated() {
        precondition(starts[i+1] - starts[i] >= delay * 0.95)
    }
case "recheck":
    func click(_ name: String) -> String {
        let request = ["app": "Fixture", "steps": [["op": "click", "name": name]]] as [String: Any]
        return executeRequest(try! JSONDecoder().decode(BatchRequest.self, from: JSONSerialization.data(withJSONObject: request)))
    }
    let rejected = click("Save")
    precondition(rejected.contains("no exact normalized match") && !rejected.contains("mutated_since_ocr"), rejected)
    let changed = click("Save As")
    precondition(changed.contains("mutated_since_ocr") && posted == 0, changed)
    precondition(captures == 4 && SCStream.starts.isEmpty)
case "ring":
    EngineState.shared.appCache["fixture"] = TargetApp(pid: pid, name: "Fixture")
    let frames = WindowStreamPool.shared.start(SCWindow(windowID: windowID, frame: frame))!
    frames.receive(SCScreenshotManager.buffer(255), at: visualClock())
    let first = frames.latestFrame(generation: 1, windowID: windowID, maxAgeMs: 250)!
    let output = run(["ocr": true])
    precondition(output.contains("capture_source=scstream_ring"), output)
    precondition(captures == 0 && enumerations == 0 && windowQueries == 0 && preflights == 1)
    let next = frames.latestFrame(generation: 2, windowID: windowID, maxAgeMs: 250)!
    precondition(first.image === next.image && first.history!.stamp == next.history!.stamp)
case "published":
    let read = run(["ocr": true])
    precondition(read.contains("[@o1]"), read)
    let click = ["steps": [["op": "click", "uid": "@o1"]]]
    EngineState.shared.pidMutationSeq[pid, default: 0] += 1
    onWait = { color = 1 }
    let accepted = run(click)
    precondition(!accepted.contains("! errors:") && posted == 2, accepted)
    let stale = run(click)
    precondition(stale.contains("mutated_since_ocr") && posted == 2, stale)
    _ = run(["ocr": true])
    color = 0
    let redrawn = run(click)
    precondition(redrawn.contains("mutated_since_ocr") && posted == 2, redrawn)
case "streams":
    let pool = WindowStreamPool.shared
    let first = SCWindow(windowID: 1, frame: frame)
    let original = pool.start(first)!
    for id in 2...4 { pool.start(SCWindow(windowID: CGWindowID(id), frame: frame)) }
    precondition(pool.start(first) === original && SCStream.fps[1] == 2)
    pool.start(SCWindow(windowID: 5, frame: frame))
    precondition(SCStream.fps.count == 4 && SCStream.fps[2] == nil && SCStream.fps[1] == 2)
    pool.didMutate(pid: pid, windowID: 1)
    precondition(SCStream.fps[1] == 10)
    let wait = run(["steps": [["op": "waitForVisualChange", "timeoutMs": 50]]])
    precondition(wait.contains("visual wait timed out") && wait.contains("visual_wait_ms="), wait)
    precondition(SCStream.fps[windowID] == 2)
    Thread.sleep(forTimeInterval: 1.6)
    precondition(pool.start(first) === original && SCStream.fps[1] == 2)
    pool.start(SCWindow(windowID: 1, frame: frame.offsetBy(dx: 10, dy: 20)))
    precondition(!original.isAvailable)
    pool.shutdown()
    precondition(SCStream.fps.isEmpty)
    let sharing = node("window", "Window")
    let sheet = node("window", "Confirm")
    for w in [sharing, sheet] { attrs[CFHash(w)]!.subrole = "AXDialog" }
    let share = node("button", "", parent: sharing)
    attrs[CFHash(share)]!.title = "WindowSharingSessionButton"
    _ = node("button", "OK", parent: sheet)
    windows = [sharing, root, sheet]
    let ordered = collectAppWindows(pid, includeOffSpace: false)
    precondition(ordered.map { CFHash($0) } == [root, sheet, sharing].map { CFHash($0) })
case "coverage":
    for i in 0..<100 { _ = node("button", "Button \(i)") }
    for i in 0..<150 {
        _ = node("group", "Layout \(i)")
        _ = node("image", "", "AXPress")
        _ = node("image", "Decoration", "AXShowMenu")
        let large = node("group", "Too many", "AXPress")
        for _ in 0..<4 { _ = node("group", "", parent: large) }
    }
    let group = node("group", "Toolbar", "AXPress")
    for _ in 0..<3 { _ = node("group", "", parent: group) }
    _ = node("image", "Info", "AXConfirm")
    let output = run()
    precondition(output.contains("group \"Toolbar\"") && output.contains("image \"Info\""), output)
    let count = output.split(separator: "\n").filter { $0.hasPrefix("@a") }.count
    precondition(count == 102 && count <= 115)
case "order":
    _ = node("button", "After sheets")
    let sheet = node("sheet", "First")
    _ = node("button", "Nested", parent: sheet)
    _ = node("dialog", "Second")
    let order = run().split(separator: "\n").filter { $0.hasPrefix("@a") }
    precondition(order.count == 4 && order[0].contains("First") && order[1].contains("Nested")
                 && order[2].contains("Second") && order[3].contains("After sheets"))
case "limits":
    for i in 0..<299 { _ = node("button", "Button \(i)") }
    let group = node("group", "More", "AXPress")
    _ = node("button", "Hidden", parent: group)
    let output = run()
    precondition(output.contains("truncated=true visited=301") && !output.contains("Hidden"), output)
    let subtree = run(["rootUid": "@a300"])
    precondition(subtree.contains("Hidden") && !subtree.contains("Button 0"), subtree)
    precondition(run().contains("= unchanged"))
    precondition(run(["rootUid": "@a9999"]).hasPrefix("Error:"))
    windowID += 1
    precondition(run(["rootUid": "@a300"]).hasPrefix("Error:"))
    children[CFHash(root)] = []
    for _ in 0..<2801 { _ = node("group", "") }
    precondition(run(["full": true]).contains("truncated=true visited=2800"))
case "lazy":
    lazy = true
    onWait = { _ = node("button", "Awake") }
    precondition(run().contains("Awake"))
    children[CFHash(root)] = []
    _ = run(["full": true])
    precondition(waits == [120])
case "policy":
    _ = node("button", "OK")
    let steps = [["op": "drag"], ["op": "longPress", "name": "OK"]]
    let denied = run(["steps": steps])
    precondition(denied.components(separatedBy: "code=E_BG_POLICY_VIOLATION").count == 3, denied)
    precondition(denied.contains("error=bg_policy_violation") && hid.isEmpty && posted == 0)
    let mixed = run(["steps": [["op": "swipe", "allowForegroundFallback": true], ["op": "hold", "name": "OK"]]])
    precondition(mixed.contains("E_BG_POLICY_VIOLATION") && hid == ["init", "drag", "restore"], mixed)
    hid.removeAll()
    let allowed = run(["steps": steps, "allowForegroundFallback": true])
    precondition(allowed.contains("foreground_hid=true") && !allowed.contains("! errors"), allowed)
    precondition(hid == ["init", "drag", "hold", "restore"])
    hid.removeAll()
    let continuity = run(["app": "iPhone Mirroring", "steps": steps])
    precondition(!continuity.contains("! errors") && hid == ["init", "drag", "hold", "restore"], continuity)
case "click":
    let target = node("button", "Toggle")
    let click = ["steps": [["op": "click", "name": "Toggle"]]]
    let noop = run(click)
    precondition(noop.contains("code=E_BG_CLICK_NOOP error=bg_click_noop") && posted == 2 && waits == [2, 8, 30, 40], noop)
    onWait = { attrs[CFHash(target)]?.value = "Changed" }
    let changed = run(click)
    precondition(!changed.contains("! errors") && changed.contains("Changed") && posted == 4, changed)
    let point = ["steps": [["op": "click", "x": -400, "y": 130]]]
    onWait = {}
    precondition(run(point).contains("bg_click_noop"))
    onWait = { color = 1 }
    precondition(!run(point).contains("! errors") && posted == 8)
    actions[CFHash(target)] = [kAXPressAction]
    precondition(!run(click).contains("! errors") && pressCount == 1 && posted == 8)
    captured.removeAll()
    onWait = { attrs[CFHash(target)]?.value = "Again" }
    let modified = run(["steps": [["click": "Toggle", "button": "right", "clicks": 2, "modifiers": ["cmd", "shift"]]]])
    precondition(!modified.contains("! errors") && pressCount == 1, modified)
    precondition(captured.map { $0.type } == [.rightMouseDown, .rightMouseUp, .rightMouseDown, .rightMouseUp])
    precondition(captured.map { $0.getIntegerValueField(.mouseEventClickState) } == [1, 1, 2, 2])
    precondition(captured.allSatisfy { $0.flags.contains([.maskCommand, .maskShift]) })
    let invalid = run(["steps": [["click": "Toggle", "clicks": 4]]])
    precondition(invalid.contains("! errors") && invalid.contains("released=[]") && captured.count == 4, invalid)
    precondition(pressCount == 1)
case "cache":
    let shot = ["steps": [["op": "screenshot", "value": "cache.png"]]]
    _ = run(shot)
    _ = run(shot)
    precondition(enumerations == 1 && captures == 2)
    failCapture = true
    precondition(run(shot).contains("# screenshot") && enumerations == 2 && captures == 4)
    windowID += 1
    _ = run(shot)
    precondition(enumerations == 3)
    if #available(macOS 14.0, *) { cachedWindow?.expires = .now() }
    _ = run(shot)
    precondition(enumerations == 4)
case "vision":
    _ = node("button", "Inside")
    let outside = node("button", "Outside")
    attrs[CFHash(outside)]?.x = -300
    let clip = ["x": 20, "y": 10, "w": 100, "h": 40]
    let result = run(["clip": clip, "ocr": true])
    precondition(result.contains("@ocr text \"Save\" (-560,70) [@o1]") && passes == [false, true], result)
    let snapshots = EngineState.shared.snapshots.values.first!
    precondition(snapshots.ocr?.token.frame == frame && snapshots.ocr?.token == snapshots.ax?.token)
    passes = []
    hitLevel = false
    _ = run(["steps": [["op": "ocr", "clip": clip], ["op": "screenshot", "clip": clip, "value": "icon.png"]]])
    precondition(passes == [false] && captures == 2)
    let png = NSBitmapImageRep(data: try Data(contentsOf: URL(fileURLWithPath: "icon.png")))!
    precondition(png.pixelsWide == 200 && png.pixelsHigh == 80)
    hitLevel = nil
    let fallback = run(["ocr": true, "clip": clip])
    precondition(fallback.contains("@ax-text \"Inside\"") && !fallback.contains("@ocr ") && !fallback.contains("@ax-text \"Outside\""), fallback)
    hitLevel = true
    _ = run(["ocr": true, "clip": clip])
    let click = ["steps": [["op": "click", "uid": "@o1"]]]
    precondition(run(click).contains("E_BG_CLICK_NOOP"))
    onWait = { color = 1 }
    let changed = run(click)
    precondition(!changed.contains("! errors") && posted == 4, changed)
    let invalid = run(["steps": [["op": "screenshot", "clip": ["x": 999, "y": 0, "w": 1, "h": 1]]]])
    precondition(invalid.contains("invalid or empty window clip") && !invalid.contains("# screenshot"))
case "spaces":
    _ = collectAppWindows(pid, includeOffSpace: true)
    windows = nil
    _ = collectAppWindows(pid, includeOffSpace: true)
    windows = []
    _ = collectAppWindows(pid, includeOffSpace: false)
    precondition(probes == 0)
    _ = collectAppWindows(pid, includeOffSpace: true)
    precondition(probes > 0 && probes < 30)
case "diff":
    for i in 0..<100 { _ = node("button", "Button \(i)") }
    let first = run()
    precondition(first.contains("Button 1"))
    for _ in 0..<9 { precondition(run().contains("= unchanged")) }
    precondition(run(["full": true, "diff": true]).contains("Button 1"))
    precondition(run(["steps": [["op": "snapshot"]], "diff": true]).contains("Button 1"))
    precondition(run(["agent": "other"]).contains("Button 1"))
case "settleValueBearer":
    let btn = node("button", "Equals", kAXPressAction)
    let display = node("statictext", "Result")
    attrs[CFHash(display)]?.value = "0"
    _ = run()
    // 1. Async value update after click settles automatically when settle is omitted.
    onWait = {
        attrs[CFHash(display)]?.value = "42"
        EngineState.shared.observerLock.lock()
        EngineState.shared.pidMutationSeq[pid, default: 0] &+= 1
        EngineState.shared.dirtyElementHashes[pid, default: []].insert(CFHash(btn))
        EngineState.shared.observerLock.unlock()
    }
    let clickPayload: [String: Any] = ["app": "Fixture", "ocr": false, "steps": [["op": "click", "name": "Equals"]]]
    let afterClick = executeRequest(try! JSONDecoder().decode(BatchRequest.self, from: JSONSerialization.data(withJSONObject: clickPayload)))
    precondition(afterClick.contains("42") && !afterClick.contains("= unchanged"), afterClick)
    // 2. Subsequent diff must report unchanged (value-bearer already refreshed).
    onWait = {}
    let unchanged = run(["diff": true])
    precondition(unchanged.contains("= unchanged"), unchanged)
default: fatalError(scenario)
}
