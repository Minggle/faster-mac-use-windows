// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import AppKit
import ApplicationServices
import CoreGraphics
import Darwin
import Foundation
import ImageIO
import ScreenCaptureKit
import Vision

func crc32(_ text: String) -> String {
    var crc: UInt32 = 0xFFFF_FFFF
    for byte in text.utf8 {
        crc ^= UInt32(byte)
        for _ in 0..<8 {
            crc = (crc >> 1) ^ (0xEDB8_8320 & (0 &- (crc & 1)))
        }
    }
    return String(format: "%08x", ~crc)
}

struct NodeRecord: Codable, Equatable {
    let uid: String
    let structKey: String
    let role: String
    let label: String
    let value: String
    let enabled: Bool
    let x: Int
    let y: Int
    let w: Int
    let h: Int
    var subrole: String = ""

    var compactLine: String {
        var s = "\(uid) \(role)"
        if !label.isEmpty { s += " \"\(label)\"" }
        if !value.isEmpty && value != label { s += " val=\"\(value)\"" }
        if !enabled { s += " [disabled]" }
        return s
    }

    var bodyWithoutUid: String {
        var s = role
        if !label.isEmpty { s += " \"\(label)\"" }
        if !value.isEmpty && value != label { s += " val=\"\(value)\"" }
        if !enabled { s += " [disabled]" }
        return s
    }
}

func parseNormalizedAxUid(_ raw: String?) -> String? {
    guard let c = raw?.trimmingCharacters(in: .whitespacesAndNewlines), c.count >= 3 else {
        return nil
    }
    if c.hasPrefix("@ocr") {
        let suffix = c.dropFirst(4)
        if !suffix.isEmpty && suffix.allSatisfy({ $0.isNumber }) {
            return "@o" + String(suffix)
        }
    }
    if c.hasPrefix("@o") {
        let suffix = c.dropFirst(2)
        if !suffix.isEmpty && suffix.allSatisfy({ $0.isNumber }) {
            return "@o" + String(suffix)
        }
    }
    if c.hasPrefix("@a") || c.hasPrefix("@u") || c.hasPrefix("@e") {
        let suffix = c.dropFirst(2)
        if !suffix.isEmpty && suffix.allSatisfy({ $0.isNumber }) {
            return "@a" + String(suffix)
        }
    }
    return nil
}

private func splitMenuPathString(_ raw: String) -> [String] {
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return [] }
    let normalized = trimmed
        .replacingOccurrences(of: "→", with: ">")
        .replacingOccurrences(of: "/", with: ">")
    if normalized.contains(">") {
        return normalized
            .split(separator: ">")
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }
    return [trimmed]
}

struct StepSpec: Codable {
    let op: String?
    let action: String?
    let uid: String?
    let ref: String?
    let target: String?
    let selector: String?
    let index: Int?
    let role: String?
    let name: String?
    let label: String?
    let text: String?
    let key: String?
    let value: String?
    let path: [String]?
    let files: [String]?
    let ms: Int?
    let durationMs: Int?
    let x: Int?
    let y: Int?
    let rx: Double?
    let ry: Double?
    let dx: Int?
    let dy: Int?
    let toX: Int?
    let toY: Int?
    let toRx: Double?
    let toRy: Double?
    let direction: String?
    let distance: Double?
    let count: Int?
    let optional: Bool?

    enum CodingKeys: String, CodingKey {
        case op, action, uid, ref, target, selector, index, role, name, label, text, key, value, path, menu, files, ms, durationMs, duration_ms, x, y, rx, ry, dx, dy, toX, toY, toRx, toRy, direction, distance, count, optional
        case click, tap, longPress, long_press, hold, fill, set, type, move, hover, press, wait, sleep, settle, ocr, screenshot, scroll, drag, swipe
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func decodeStr(_ k: CodingKeys) -> String? {
            if let s = try? c.decodeIfPresent(String.self, forKey: k) { return s }
            if let i = try? c.decodeIfPresent(Int.self, forKey: k) { return String(i) }
            if let d = try? c.decodeIfPresent(Double.self, forKey: k) { return String(d) }
            if let b = try? c.decodeIfPresent(Bool.self, forKey: k) { return String(b) }
            return nil
        }
        func decodeNonBoolStr(_ k: CodingKeys) -> String? {
            if (try? c.decodeIfPresent(Bool.self, forKey: k)) != nil { return nil }
            return decodeStr(k)
        }
        func decodeInt(_ k: CodingKeys) -> Int? {
            if let i = try? c.decodeIfPresent(Int.self, forKey: k) { return i }
            if let d = try? c.decodeIfPresent(Double.self, forKey: k) { return Int(d.rounded()) }
            if let s = try? c.decodeIfPresent(String.self, forKey: k) {
                let clean = s.trimmingCharacters(in: .whitespacesAndNewlines)
                if let i = Int(clean) { return i }
                if let d = Double(clean) { return Int(d.rounded()) }
            }
            return nil
        }
        func decodeDouble(_ k: CodingKeys) -> Double? {
            if let d = try? c.decodeIfPresent(Double.self, forKey: k) { return d }
            if let i = try? c.decodeIfPresent(Int.self, forKey: k) { return Double(i) }
            if let s = try? c.decodeIfPresent(String.self, forKey: k) {
                return Double(s.trimmingCharacters(in: .whitespacesAndNewlines))
            }
            return nil
        }
        var parsedOp = decodeStr(.op)
        let parsedAction = decodeStr(.action)
        var parsedTarget = decodeStr(.target)
        var parsedText = decodeStr(.text)
        var parsedKey = decodeStr(.key)
        var parsedValue = decodeStr(.value)
        var parsedMs = decodeInt(.ms)
        let parsedDurationMs = decodeInt(.durationMs) ?? decodeInt(.duration_ms)
        var parsedDy = decodeInt(.dy)
        var parsedDirection = decodeStr(.direction)

        if (parsedOp ?? parsedAction ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let shorthandOrder: [(CodingKeys, String)] = [
                (.click, "click"), (.tap, "click"), (.longPress, "longPress"), (.long_press, "longPress"), (.hold, "longPress"),
                (.fill, "set"), (.set, "set"),
                (.type, "type"), (.move, "move"), (.hover, "move"), (.press, "press"),
                (.key, "key"), (.menu, "menu"), (.wait, "wait"), (.sleep, "wait"),
                (.settle, "settle"), (.ocr, "ocr"), (.screenshot, "screenshot"),
                (.scroll, "scroll"), (.drag, "drag"), (.swipe, "drag")
            ]
            for (k, opName) in shorthandOrder where c.contains(k) {
                parsedOp = opName
                switch opName {
                case "click", "move", "longPress":
                    if parsedTarget == nil { parsedTarget = decodeNonBoolStr(k) }
                case "set":
                    if parsedValue == nil { parsedValue = decodeNonBoolStr(k) }
                case "type":
                    if parsedText == nil { parsedText = decodeNonBoolStr(k) }
                case "press":
                    if parsedKey == nil { parsedKey = decodeNonBoolStr(k) }
                case "wait":
                    if parsedMs == nil { parsedMs = decodeInt(k) }
                case "screenshot":
                    if parsedValue == nil { parsedValue = decodeNonBoolStr(k) }
                case "scroll":
                    if parsedDy == nil {
                        if let i = decodeInt(k) {
                            parsedDy = i
                        } else if parsedDirection == nil {
                            parsedDirection = decodeNonBoolStr(k)
                        }
                    }
                case "drag":
                    if parsedDirection == nil { parsedDirection = decodeNonBoolStr(k) }
                default:
                    break
                }
                break
            }
        }

        self.op = parsedOp
        self.action = parsedAction
        self.uid = decodeStr(.uid)
        self.ref = decodeStr(.ref)
        self.target = parsedTarget
        self.selector = decodeStr(.selector)
        self.index = decodeInt(.index)
        self.role = decodeStr(.role)
        self.name = decodeStr(.name)
        self.label = decodeStr(.label)
        self.text = parsedText
        self.key = parsedKey
        self.value = parsedValue
        if let arr = (try? c.decodeIfPresent([String].self, forKey: .path)) ?? (try? c.decodeIfPresent([String].self, forKey: .menu)) {
            self.path = arr
        } else if let str = decodeStr(.path) ?? decodeStr(.menu) {
            let split = splitMenuPathString(str)
            self.path = split.isEmpty ? nil : split
        } else {
            self.path = nil
        }
        if let fArr = try? c.decodeIfPresent([String].self, forKey: .files) {
            self.files = fArr
        } else if let fStr = decodeStr(.files), !fStr.isEmpty {
            self.files = [fStr]
        } else {
            self.files = nil
        }
        self.ms = parsedMs
        self.durationMs = parsedDurationMs
        self.x = decodeInt(.x)
        self.y = decodeInt(.y)
        self.rx = decodeDouble(.rx)
        self.ry = decodeDouble(.ry)
        self.dx = decodeInt(.dx)
        self.dy = parsedDy
        self.toX = decodeInt(.toX)
        self.toY = decodeInt(.toY)
        self.toRx = decodeDouble(.toRx)
        self.toRy = decodeDouble(.toRy)
        self.direction = parsedDirection
        self.distance = decodeDouble(.distance)
        self.count = decodeInt(.count)
        self.optional = try? c.decodeIfPresent(Bool.self, forKey: .optional)
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(op, forKey: .op)
        try c.encodeIfPresent(action, forKey: .action)
        try c.encodeIfPresent(uid, forKey: .uid)
        try c.encodeIfPresent(ref, forKey: .ref)
        try c.encodeIfPresent(target, forKey: .target)
        try c.encodeIfPresent(selector, forKey: .selector)
        try c.encodeIfPresent(index, forKey: .index)
        try c.encodeIfPresent(role, forKey: .role)
        try c.encodeIfPresent(name, forKey: .name)
        try c.encodeIfPresent(label, forKey: .label)
        try c.encodeIfPresent(text, forKey: .text)
        try c.encodeIfPresent(key, forKey: .key)
        try c.encodeIfPresent(value, forKey: .value)
        try c.encodeIfPresent(path, forKey: .path)
        try c.encodeIfPresent(files, forKey: .files)
        try c.encodeIfPresent(ms, forKey: .ms)
        try c.encodeIfPresent(durationMs, forKey: .durationMs)
        try c.encodeIfPresent(x, forKey: .x)
        try c.encodeIfPresent(y, forKey: .y)
        try c.encodeIfPresent(rx, forKey: .rx)
        try c.encodeIfPresent(ry, forKey: .ry)
        try c.encodeIfPresent(dx, forKey: .dx)
        try c.encodeIfPresent(dy, forKey: .dy)
        try c.encodeIfPresent(toX, forKey: .toX)
        try c.encodeIfPresent(toY, forKey: .toY)
        try c.encodeIfPresent(toRx, forKey: .toRx)
        try c.encodeIfPresent(toRy, forKey: .toRy)
        try c.encodeIfPresent(direction, forKey: .direction)
        try c.encodeIfPresent(distance, forKey: .distance)
        try c.encodeIfPresent(count, forKey: .count)
        try c.encodeIfPresent(optional, forKey: .optional)
    }

    var effectiveMenuPath: [String]? {
        if let p = path, !p.isEmpty { return p }
        for cand in [target, name, label, value, text] {
            if let s = cand {
                let split = splitMenuPathString(s)
                if !split.isEmpty { return split }
            }
        }
        return nil
    }

    var effectiveOp: String {
        let raw = (op ?? action ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch raw {
        case "press":
            if key != nil && uid == nil && ref == nil && target == nil && label == nil && index == nil {
                return "key"
            }
            return "click"
        case "type":
            let hasExplicitTarget = (uid != nil || ref != nil || target != nil || selector != nil || label != nil || index != nil)
                || (name != nil && (value != nil || text != nil))
                || (effectiveUid != nil)
            if hasExplicitTarget {
                return "set"
            }
            return "type"
        case "tap":
            return "click"
        case "longpress", "long_press", "hold":
            return "longPress"
        case "fill", "input":
            return "set"
        case "hover", "cursor", "point":
            return "move"
        case "sleep", "delay":
            return "wait"
        case "hotkey", "shortcut":
            return "key"
        case "scroll", "wheel":
            return "scroll"
        case "drag", "swipe":
            return "drag"
        default:
            return raw
        }
    }

    var effectiveDurationMs: Int? {
        return durationMs ?? ms
    }

    // Keep malformed explicit references authoritative, including in diagnostics.
    // A plain ref such as "Save" is a label.
    var explicitUidTarget: String? {
        if let token = uid?.trimmingCharacters(in: .whitespacesAndNewlines), !token.isEmpty {
            return token
        }
        if let token = ref?.trimmingCharacters(in: .whitespacesAndNewlines), token.hasPrefix("@") {
            return token
        }
        for cand in [target, selector, name, label] {
            if let norm = parseNormalizedAxUid(cand) {
                return norm
            }
        }
        return nil
    }

    var effectiveUid: String? {
        parseNormalizedAxUid(explicitUidTarget)
    }

    var effectiveName: String? {
        for cand in [name, label, target, ref, selector] {
            if let c = cand?.trimmingCharacters(in: .whitespacesAndNewlines), !c.isEmpty,
               parseNormalizedAxUid(c) == nil {
                return c
            }
        }
        return nil
    }

    var effectiveValue: String? {
        return value ?? text
    }

    var effectiveKey: String? {
        for cand in [key, name, value, text, target] {
            if let c = cand?.trimmingCharacters(in: .whitespacesAndNewlines), !c.isEmpty {
                return c
            }
        }
        return nil
    }
}

enum WindowSpec: Codable {
    case titleOrUrl(String)
    case index(Int)

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let idx = try? container.decode(Int.self) {
            self = .index(idx)
        } else if let str = try? container.decode(String.self) {
            self = .titleOrUrl(str)
        } else {
            self = .titleOrUrl("")
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .titleOrUrl(let s): try container.encode(s)
        case .index(let i): try container.encode(i)
        }
    }
}

struct PreviewNodeSpec: Codable {
    let uid: String?
    let role: String?
    let label: String?
    let value: String?
    let x: Int?
    let y: Int?
    let w: Int?
    let h: Int?
}

struct StatusUpdateSpec: Codable {
    let state: String?
    let surface: String?
    let target: String?
    let op: String?
    let agent: String?
    let stepCount: Int?
    let cursorX: Int?
    let cursorY: Int?
    let cursorLabel: String?
    let winW: Int?
    let winH: Int?
    let previewPath: String?
    let previewNodes: [PreviewNodeSpec]?
    let isHeadless: Bool?
}

struct BatchRequest: Codable {
    let agent: String?
    let agentLabel: String?
    let cursor: String?
    let app: String?
    let window: WindowSpec?
    let windowIndex: Int?
    let url: String?
    let windowUrl: String?
    let query: String?
    let steps: [StepSpec]?
    let diff: Bool?
    let fullPage: Bool?
    let includeWebArea: Bool?
    let settle: Bool?
    let reset: Bool?
    let showDocs: Bool?
    let ocr: Bool?
    let getCursors: Bool?
    let stop: Bool?
    let resume: Bool?
    let statusBar: Bool?
    let requestAccessibility: Bool?
    let requestScreenCapture: Bool?
    let clickStatusBar: Bool?
    let highlightWindow: Bool?
    let togglePreview: Bool?
    let toggleZoom: Bool?
    let liveView: Bool?
    let menuOutline: Bool?
    let menuAction: String?
    let dumpUiSnapshots: String?
    let bounds: Bool?
    let statusUpdate: StatusUpdateSpec?
    let imagePath: String?
    let clipX: Double?
    let clipY: Double?
    let clipW: Double?
    let clipH: Double?

    var effectiveAgent: String {
        let raw = (agent ?? cursor ?? "default").trimmingCharacters(in: .whitespacesAndNewlines)
        return raw.isEmpty ? "default" : raw
    }

    var effectiveWindowIndex: Int? {
        if let idx = windowIndex { return idx }
        if case .index(let idx) = window { return idx }
        if case .titleOrUrl(let raw) = window {
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if let direct = Int(trimmed) { return direct }
            if trimmed.hasPrefix("#"), let n = Int(trimmed.dropFirst()) { return n }
            if trimmed.hasPrefix("index:"), let n = Int(trimmed.dropFirst(6).trimmingCharacters(in: .whitespaces)) { return n }
        }
        return nil
    }

    var effectiveWindowFilter: String? {
        if effectiveWindowIndex != nil { return nil }
        if case .titleOrUrl(let raw) = window {
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
        }
        return nil
    }

    var effectiveUrlFilter: String? {
        for cand in [windowUrl, url] {
            if let c = cand?.trimmingCharacters(in: .whitespacesAndNewlines), !c.isEmpty {
                return c
            }
        }
        return nil
    }
}

struct VirtualCursorState: Codable {
    let agent: String
    let app: String
    let window: String
    let uid: String
    let label: String
    let x: Int
    let y: Int
    let lastOp: String
}

struct TargetApp {
    let pid: pid_t
    let name: String
    var windowID = kCGNullWindowID
}

final class EngineState {
    static let shared = EngineState()

    let lock = NSLock()
    var nextUidCounter: Int = 1
    var cfHashToUid: [UInt: String] = [:]
    var structKeyToUid: [String: String] = [:]
    var uidToElement: [String: AXUIElement] = [:]
    var uidToRecord: [String: NodeRecord] = [:]
    var uidOrder: [String] = []
    let maxRefCache = 4000

    var windowBaselines: [String: [NodeRecord]] = [:]
    var windowCrc: [String: String] = [:]
    var latestWindowNodes: [String: [NodeRecord]] = [:]
    var latestWindowElements: [String: [AXUIElement]] = [:]
    var latestOCRRecords: [String: [NodeRecord]] = [:]
    var latestOCRMeta: [String: OCRSnapshotMeta] = [:]
    var lastReportedWinOrigin: [String: (x: Int, y: Int)] = [:]
    var lastReportedWinFrame: [String: CGRect] = [:]
    var lastOCRSummaryTexts: [String: [String]] = [:]
    var windowSyncedSeq: [String: UInt64] = [:]
    var cachedAppWindows: [String: (AXUIElement, String)] = [:]
    var appCache: [String: TargetApp] = [:]
    var appPidByKey: [String: pid_t] = [:]
    var prunedWebAreaWindows: Set<String> = []
    var wokenPids: Set<pid_t> = []
    var wokenAtNanos: [pid_t: UInt64] = [:]
    var lazyAxAcceptedPids: Set<pid_t> = []
    var postWakeRewalkedPids: Set<pid_t> = []
    var documentedApps: Set<String> = []
    var documentedBlindWindows: Set<String> = []
    var agentCursors: [String: VirtualCursorState] = [:]
    var agentCursorWinKey: [String: String] = [:]

    func invalidateAppWindows(forPid pid: pid_t) {
        let prefix = "\(pid)|"
        cachedAppWindows = cachedAppWindows.filter { !$0.key.hasPrefix(prefix) }
    }

    func purgeAppPid(_ oldPid: pid_t, appNameLower: String) {
        invalidateAppWindows(forPid: oldPid)
        let exactWinPrefix = "\(appNameLower):p\(oldPid):"
        let exactBaseNeedle = "|\(exactWinPrefix)"
        var removedUids: Set<String> = []
        structKeyToUid = structKeyToUid.filter { (sKey, uid) in
            if sKey.hasPrefix(exactWinPrefix) {
                removedUids.insert(uid)
                return false
            }
            return true
        }
        for uid in removedUids {
            uidToElement.removeValue(forKey: uid)
            uidToRecord.removeValue(forKey: uid)
        }
        if !removedUids.isEmpty {
            cfHashToUid = cfHashToUid.filter { !removedUids.contains($0.value) }
            uidOrder.removeAll { removedUids.contains($0) }
        }
        latestWindowNodes = latestWindowNodes.filter { !$0.key.hasPrefix(exactWinPrefix) }
        latestWindowElements = latestWindowElements.filter { !$0.key.hasPrefix(exactWinPrefix) }
        latestOCRRecords = latestOCRRecords.filter { !$0.key.hasPrefix(exactWinPrefix) }
        latestOCRMeta = latestOCRMeta.filter { !$0.key.hasPrefix(exactWinPrefix) }
        lastReportedWinOrigin = lastReportedWinOrigin.filter { !$0.key.hasPrefix(exactWinPrefix) }
        lastReportedWinFrame = lastReportedWinFrame.filter { !$0.key.hasPrefix(exactWinPrefix) }
        prunedWebAreaWindows = Set(prunedWebAreaWindows.filter { !$0.hasPrefix(exactWinPrefix) })
        windowSyncedSeq = windowSyncedSeq.filter { !$0.key.hasPrefix(exactWinPrefix) }
        windowBaselines = windowBaselines.filter { !$0.key.contains(exactBaseNeedle) }
        windowCrc = windowCrc.filter { !$0.key.contains(exactBaseNeedle) }
        lastOCRSummaryTexts = lastOCRSummaryTexts.filter { !$0.key.contains(exactBaseNeedle) }
        documentedBlindWindows = Set(documentedBlindWindows.filter { !$0.contains(exactBaseNeedle) })
        agentCursorWinKey = agentCursorWinKey.filter { !$0.value.hasPrefix(exactWinPrefix) }
        wokenPids.remove(oldPid)
        wokenAtNanos.removeValue(forKey: oldPid)
        lazyAxAcceptedPids.remove(oldPid)
        postWakeRewalkedPids.remove(oldPid)
    }

    // Push-based AXObserver state per PID
    let observerLock = NSLock()
    var observersByPid: [pid_t: AXObserver] = [:]
    var pidMutationSeq: [pid_t: UInt64] = [:]
    var dirtyElementHashes: [pid_t: Set<UInt>] = [:]
    var structuralDirtyPids: Set<pid_t> = []
    var observerRunLoop: CFRunLoop?
    var observerThreadStarted: Bool = false

    func currentPidSeq(_ pid: pid_t) -> UInt64 {
        observerLock.lock()
        defer { observerLock.unlock() }
        return pidMutationSeq[pid, default: 0]
    }

    func isStructurallyDirty(_ pid: pid_t) -> Bool {
        observerLock.lock()
        defer { observerLock.unlock() }
        return structuralDirtyPids.contains(pid)
    }

    func consumeDirtyState(_ pid: pid_t) -> (seq: UInt64, structural: Bool, hashes: Set<UInt>) {
        observerLock.lock()
        defer { observerLock.unlock() }
        let seq = pidMutationSeq[pid, default: 0]
        let structural = structuralDirtyPids.remove(pid) != nil
        let hashes = dirtyElementHashes.removeValue(forKey: pid) ?? []
        return (seq, structural, hashes)
    }

    func reset(agent: String? = nil) {
        if let ag = agent, !ag.isEmpty && ag != "all" {
            let prefix = "\(ag)|"
            windowBaselines = windowBaselines.filter { !$0.key.hasPrefix(prefix) }
            windowCrc = windowCrc.filter { !$0.key.hasPrefix(prefix) }
            lastOCRSummaryTexts = lastOCRSummaryTexts.filter { !$0.key.hasPrefix(prefix) }
            documentedApps = Set(documentedApps.filter { !$0.hasPrefix(prefix) })
            documentedBlindWindows = Set(documentedBlindWindows.filter { !$0.hasPrefix(prefix) })
            agentCursors.removeValue(forKey: ag)
            agentCursorWinKey.removeValue(forKey: ag)
            return
        }
        nextUidCounter = 1
        cfHashToUid.removeAll()
        structKeyToUid.removeAll()
        uidToElement.removeAll()
        uidToRecord.removeAll()
        uidOrder.removeAll()
        windowBaselines.removeAll()
        windowCrc.removeAll()
        latestWindowNodes.removeAll()
        latestWindowElements.removeAll()
        latestOCRRecords.removeAll()
        latestOCRMeta.removeAll()
        lastReportedWinOrigin.removeAll()
        lastReportedWinFrame.removeAll()
        lastOCRSummaryTexts.removeAll()
        prunedWebAreaWindows.removeAll()
        windowSyncedSeq.removeAll()
        cachedAppWindows.removeAll()
        appCache.removeAll()
        appPidByKey.removeAll()
        wokenPids.removeAll()
        wokenAtNanos.removeAll()
        lazyAxAcceptedPids.removeAll()
        postWakeRewalkedPids.removeAll()
        documentedApps.removeAll()
        documentedBlindWindows.removeAll()
        agentCursors.removeAll()
        agentCursorWinKey.removeAll()
        observerLock.lock()
        dirtyElementHashes.removeAll()
        structuralDirtyPids.removeAll()
        observerLock.unlock()
    }

    func registerElement(_ el: AXUIElement, structKey: String, usedInPass: inout Set<String>) -> String {
        let h = CFHash(el)
        let uid: String
        if let existing = cfHashToUid[h], !usedInPass.contains(existing) {
            uid = existing
        } else if let existingByStruct = structKeyToUid[structKey],
                  !usedInPass.contains(existingByStruct) {
            uid = existingByStruct
            cfHashToUid[h] = uid
        } else {
            uid = "@a\(nextUidCounter)"
            nextUidCounter += 1
            cfHashToUid[h] = uid
        }
        usedInPass.insert(uid)
        structKeyToUid[structKey] = uid
        uidToElement[uid] = el
        uidOrder.append(uid)
        if uidOrder.count > maxRefCache {
            let evicted = uidOrder.removeFirst()
            uidToElement.removeValue(forKey: evicted)
            uidToRecord.removeValue(forKey: evicted)
        }
        return uid
    }
}

let batchAttrNames: [String] = [
    kAXRoleAttribute as String,
    kAXTitleAttribute as String,
    kAXDescriptionAttribute as String,
    kAXValueAttribute as String,
    kAXEnabledAttribute as String,
    kAXPositionAttribute as String,
    kAXSizeAttribute as String,
    kAXSubroleAttribute as String
]
let batchAttrsCF = batchAttrNames as CFArray

struct FastAXAttrs {
    var role: String = ""
    var subrole: String = ""
    var title: String = ""
    var desc: String = ""
    var value: String = ""
    var enabled: Bool = true
    var x: Int = 0
    var y: Int = 0
    var w: Int = 0
    var h: Int = 0
}

func cleanText(_ anyVal: AnyObject?) -> String {
    guard let val = anyVal else { return "" }
    if CFGetTypeID(val) == CFNullGetTypeID() { return "" }
    if let s = val as? String {
        return s.replacingOccurrences(of: "\n", with: " ")
            .replacingOccurrences(of: "\r", with: " ")
            .trimmingCharacters(in: .whitespaces)
    }
    if let u = val as? URL {
        return u.absoluteString.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    if let u = val as? NSURL, let s = u.absoluteString {
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    if let n = val as? NSNumber {
        return n.stringValue
    }
    return ""
}

func axString(_ el: AXUIElement, _ attr: String) -> String {
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, attr as CFString, &ref) == .success, let val = ref else { return "" }
    return cleanText(val)
}

func axChildren(_ el: AXUIElement) -> [AXUIElement] {
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(el, kAXChildrenAttribute as CFString, &ref) == .success,
          let arr = ref as? [AXUIElement] else { return [] }
    return arr
}

func readBatchedAttrs(_ el: AXUIElement) -> FastAXAttrs {
    var out = FastAXAttrs()
    var valuesRef: CFArray?
    let err = AXUIElementCopyMultipleAttributeValues(el, batchAttrsCF, [], &valuesRef)
    if err == .success, let cfArr = valuesRef, CFArrayGetCount(cfArr) == batchAttrNames.count {
        func item(_ idx: Int) -> AnyObject? {
            guard let ptr = CFArrayGetValueAtIndex(cfArr, idx) else { return nil }
            let obj = Unmanaged<AnyObject>.fromOpaque(ptr).takeUnretainedValue()
            if CFGetTypeID(obj) == AXValueGetTypeID() {
                let axv = obj as! AXValue
                if AXValueGetType(axv) == .axError { return nil }
            }
            return obj
        }
        let rawRole = cleanText(item(0))
        out.role = rawRole.hasPrefix("AX") ? String(rawRole.dropFirst(2)).lowercased() : rawRole.lowercased()
        out.title = cleanText(item(1))
        out.desc = cleanText(item(2))
        out.value = cleanText(item(3))
        if let b = item(4) as? Bool {
            out.enabled = b
        }
        if let posObj = item(5), CFGetTypeID(posObj) == AXValueGetTypeID() {
            var pt = CGPoint.zero
            if AXValueGetValue(posObj as! AXValue, .cgPoint, &pt) {
                out.x = Int(pt.x)
                out.y = Int(pt.y)
            }
        }
        if let szObj = item(6), CFGetTypeID(szObj) == AXValueGetTypeID() {
            var sz = CGSize.zero
            if AXValueGetValue(szObj as! AXValue, .cgSize, &sz) {
                out.w = Int(sz.width)
                out.h = Int(sz.height)
            }
        }
        out.subrole = cleanText(item(7))
        return out
    }
    let rawRole = axString(el, kAXRoleAttribute)
    out.role = rawRole.hasPrefix("AX") ? String(rawRole.dropFirst(2)).lowercased() : rawRole.lowercased()
    out.subrole = axString(el, kAXSubroleAttribute)
    out.title = axString(el, kAXTitleAttribute)
    out.desc = axString(el, kAXDescriptionAttribute)
    out.value = axString(el, kAXValueAttribute)
    return out
}

let interactiveRoles: Set<String> = [
    "button", "textfield", "textarea", "searchfield", "checkbox", "radiobutton",
    "combobox", "popupbutton", "menuitem", "tab", "link", "statictext", "slider",
    "row", "cell", "incrementor", "switch", "disclosuretriangle", "sheet", "dialog"
]

let axObserverCallback: AXObserverCallback = { _, element, notification, refcon in
    guard let refcon = refcon else { return }
    let pid = pid_t(Int(bitPattern: refcon))
    let notif = notification as String
    let elemHash = CFHash(element)
    let state = EngineState.shared
    state.observerLock.lock()
    state.pidMutationSeq[pid, default: 0] &+= 1
    state.dirtyElementHashes[pid, default: []].insert(elemHash)
    if notif == (kAXUIElementDestroyedNotification as String)
        || notif == (kAXCreatedNotification as String)
        || notif == (kAXWindowCreatedNotification as String)
        || notif == (kAXLayoutChangedNotification as String)
        || notif == (kAXFocusedWindowChangedNotification as String) {
        state.structuralDirtyPids.insert(pid)
    }
    state.observerLock.unlock()
}

func ensureAXObserverRunLoop() -> CFRunLoop? {
    let state = EngineState.shared
    state.observerLock.lock()
    if let rl = state.observerRunLoop {
        state.observerLock.unlock()
        return rl
    }
    if !state.observerThreadStarted {
        state.observerThreadStarted = true
        let sem = DispatchSemaphore(value: 0)
        let t = Thread {
            let rl = CFRunLoopGetCurrent()
            state.observerLock.lock()
            state.observerRunLoop = rl
            state.observerLock.unlock()
            sem.signal()
            var ctx = CFRunLoopSourceContext()
            if let dummySrc = CFRunLoopSourceCreate(kCFAllocatorDefault, 0, &ctx) {
                CFRunLoopAddSource(rl, dummySrc, .defaultMode)
            }
            CFRunLoopRun()
        }
        t.name = "fmu-ax-observer"
        t.qualityOfService = .userInteractive
        t.start()
        state.observerLock.unlock()
        _ = sem.wait(timeout: .now() + 0.5)
        state.observerLock.lock()
    }
    let rl = state.observerRunLoop
    state.observerLock.unlock()
    return rl
}

func ensureAXObserver(_ pid: pid_t, appElement: AXUIElement) {
    let state = EngineState.shared
    state.observerLock.lock()
    if state.observersByPid[pid] != nil {
        state.observerLock.unlock()
        return
    }
    state.observerLock.unlock()

    guard let rl = ensureAXObserverRunLoop() else { return }
    var obsRef: AXObserver?
    guard AXObserverCreate(pid, axObserverCallback, &obsRef) == .success,
          let obs = obsRef else { return }

    let refcon = UnsafeMutableRawPointer(bitPattern: Int(pid))
    let notifications: [String] = [
        kAXValueChangedNotification as String,
        kAXTitleChangedNotification as String,
        kAXUIElementDestroyedNotification as String,
        kAXCreatedNotification as String,
        kAXWindowCreatedNotification as String,
        kAXFocusedWindowChangedNotification as String,
        kAXFocusedUIElementChangedNotification as String,
        kAXSelectedChildrenChangedNotification as String,
        kAXLayoutChangedNotification as String
    ]
    for notif in notifications {
        _ = AXObserverAddNotification(obs, appElement, notif as CFString, refcon)
    }
    CFRunLoopAddSource(rl, AXObserverGetRunLoopSource(obs), .defaultMode)
    CFRunLoopWakeUp(rl)

    state.observerLock.lock()
    state.observersByPid[pid] = obs
    state.observerLock.unlock()
}

func wakeLazyAXIfNeeded(_ pid: pid_t, appElement: AXUIElement) {
    let state = EngineState.shared
    if !state.wokenPids.contains(pid) {
        state.wokenPids.insert(pid)
        state.wokenAtNanos[pid] = DispatchTime.now().uptimeNanoseconds
        let manualErr = AXUIElementSetAttributeValue(appElement, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        let enhErr = AXUIElementSetAttributeValue(appElement, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        if manualErr == .success || enhErr == .success {
            state.lazyAxAcceptedPids.insert(pid)
        }
    }
    ensureAXObserver(pid, appElement: appElement)
}

func collectDescendantStaticText(
    _ el: AXUIElement,
    initialChildren: [AXUIElement]? = nil,
    maxNodes: Int = 96
) -> (text: String, staticCount: Int, childCount: Int) {
    let topChildren = initialChildren ?? axChildren(el)
    if topChildren.isEmpty {
        return ("", 0, 0)
    }
    var visited = 0
    var blockParts: [String] = []
    var staticCount = 0
    for top in topChildren {
        if visited >= maxNodes { break }
        visited += 1
        let rawRole = axString(top, kAXRoleAttribute)
        let r = rawRole.hasPrefix("AX") ? String(rawRole.dropFirst(2)).lowercased() : rawRole.lowercased()
        if r == "statictext" {
            staticCount += 1
            let v = axString(top, kAXValueAttribute)
            let t = !v.isEmpty ? v : axString(top, kAXTitleAttribute)
            if !t.isEmpty {
                blockParts.append(t)
            }
        } else {
            var inlineRuns: [String] = []
            var stack: [AXUIElement] = axChildren(top)
            while !stack.isEmpty && visited < maxNodes {
                let cur = stack.removeFirst()
                visited += 1
                let crRaw = axString(cur, kAXRoleAttribute)
                let cr = crRaw.hasPrefix("AX") ? String(crRaw.dropFirst(2)).lowercased() : crRaw.lowercased()
                if cr == "statictext" {
                    staticCount += 1
                    let v = axString(cur, kAXValueAttribute)
                    let t = !v.isEmpty ? v : axString(cur, kAXTitleAttribute)
                    if !t.isEmpty {
                        inlineRuns.append(t)
                    }
                } else {
                    let ch = axChildren(cur)
                    if !ch.isEmpty {
                        stack.insert(contentsOf: ch, at: 0)
                    }
                }
            }
            let joined = inlineRuns.joined(separator: "").trimmingCharacters(in: .whitespaces)
            if !joined.isEmpty {
                blockParts.append(joined)
            }
        }
    }
    return (blockParts.joined(separator: " "), staticCount, topChildren.count)
}

func isElementInWebArea(_ el: AXUIElement) -> Bool {
    var cur: AXUIElement? = el
    for _ in 0..<64 {
        guard let c = cur else { break }
        let role = axString(c, kAXRoleAttribute)
        if role == "AXWebArea" {
            return true
        }
        if role == "AXWindow" || role == "AXApplication" || role.isEmpty {
            break
        }
        var parentRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(c, kAXParentAttribute as CFString, &parentRef) == .success,
           let p = parentRef {
            cur = (p as! AXUIElement)
        } else {
            break
        }
    }
    return false
}

func selectAllViaAX(_ el: AXUIElement) -> Bool {
    var charCount = 65535
    var numRef: CFTypeRef?
    if AXUIElementCopyAttributeValue(el, kAXNumberOfCharactersAttribute as CFString, &numRef) == .success,
       let n = numRef as? NSNumber {
        charCount = max(n.intValue, 0)
    }
    var range = CFRange(location: 0, length: max(charCount, 65535))
    guard let rangeVal = AXValueCreate(.cfRange, &range) else { return false }
    return AXUIElementSetAttributeValue(el, kAXSelectedTextRangeAttribute as CFString, rangeVal) == .success
}

func replaceViaAXSelectedText(_ el: AXUIElement, text: String) -> Bool {
    _ = selectAllViaAX(el)
    return AXUIElementSetAttributeValue(el, kAXSelectedTextAttribute as CFString, text as CFTypeRef) == .success
}

private let sensitiveLabelKeywords: [String] = [
    "card", "cvv", "cvc", "security code", "expir", "password", "passcode",
    "pin", "ssn", "social security", "routing", "account number", "secret",
    "token", "otp", "verification code",
]

func redactSensitivePreview(_ text: String, label: String, isSecure: Bool) -> String {
    if isSecure {
        return "<redacted>"
    }
    let lowerLabel = label.lowercased()
    if !text.isEmpty && sensitiveLabelKeywords.contains(where: { lowerLabel.contains($0) }) {
        return "<redacted len=\(text.count)>"
    }
    var sanitized = text
    if let regex = try? NSRegularExpression(pattern: "(?<!\\d)(?:\\d[ -]?){11,18}\\d(?!\\d)") {
        let range = NSRange(sanitized.startIndex..., in: sanitized)
        sanitized = regex.stringByReplacingMatches(in: sanitized, range: range, withTemplate: "<redacted-pan>")
    }
    return sanitized.count > 80 ? String(sanitized.prefix(80)) + "..." : sanitized
}

func verifyElementSetValue(
    _ el: AXUIElement,
    role: String,
    inWebArea: Bool,
    isSecure: Bool,
    expectedClean: String,
    usedPureAXOnlyOnWebRichText: Bool = false
) -> (verified: Bool, actual: String) {
    let rawVal = axString(el, kAXValueAttribute)
    if isSecure {
        return (true, rawVal)
    }
    if role == "textarea" {
        let desc = collectDescendantStaticText(el)
        let effective = (!desc.text.isEmpty && (desc.staticCount > 1 || desc.text.count > rawVal.count))
            ? desc.text
            : rawVal
        if inWebArea && desc.childCount > 0 {
            if usedPureAXOnlyOnWebRichText {
                return (false, effective)
            }
            if expectedClean.isEmpty {
                return (rawVal.isEmpty && desc.text.isEmpty, effective)
            }
            let ok = (!desc.text.isEmpty && desc.text == expectedClean)
                || (desc.staticCount == 0 && rawVal == expectedClean)
            return (ok, effective)
        }
        return (effective == expectedClean, effective)
    }
    if rawVal == expectedClean {
        return (true, rawVal)
    }
    let expectedDigits = expectedClean.filter { $0.isASCII && $0.isNumber }
    if expectedDigits.count >= 12 && expectedDigits.count <= 19 {
        let actualDigits = rawVal.filter { $0.isASCII && $0.isNumber }
        if actualDigits == expectedDigits {
            return (true, rawVal)
        }
    }
    return (false, rawVal)
}

func detectDisabledNSOpenPanel(nodes: [NodeRecord]) -> NodeRecord? {
    let hasSheetOrDialog = nodes.contains { n in
        (n.role == "sheet" || n.role == "dialog")
    }
    guard hasSheetOrDialog else { return nil }
    let hasCancel = nodes.contains { n in
        n.role == "button" && ["cancel", "取消"].contains(n.label.lowercased())
    }
    guard hasCancel else { return nil }
    let openLabels: Set<String> = ["open", "打开", "打開", "choose", "选择", "upload", "上传"]
    return nodes.first { n in
        n.role == "button" && !n.enabled && openLabels.contains(n.label.lowercased())
    }
}

let dedicatedBrowserBundleIds: Set<String> = [
    "com.google.chrome",
    "com.google.chrome.canary",
    "com.google.chrome.beta",
    "org.chromium.chromium",
    "com.brave.browser",
    "company.thebrowser.browser",
    "com.microsoft.edgemac",
    "com.apple.safari",
    "org.mozilla.firefox"
]

let dedicatedBrowserNames: Set<String> = [
    "google chrome",
    "google chrome canary",
    "chromium",
    "brave browser",
    "arc",
    "microsoft edge",
    "safari",
    "firefox"
]

func isDedicatedWebBrowserApp(_ app: TargetApp) -> Bool {
    if let running = NSRunningApplication(processIdentifier: app.pid),
       let bid = running.bundleIdentifier?.lowercased(),
       dedicatedBrowserBundleIds.contains(bid) {
        return true
    }
    return dedicatedBrowserNames.contains(app.name.lowercased())
}

func walkAXTree(
    _ root: AXUIElement,
    winKey: String,
    query: String? = nil,
    maxElements: Int = 300,
    skipWebArea: Bool = false,
    persistPrunedState: Bool = true
) -> (nodes: [NodeRecord], elements: [AXUIElement], prunedWebArea: Bool) {
    var records: [NodeRecord] = []
    var elements: [AXUIElement] = []
    var stack: [AXUIElement] = [root]
    var visited = 0
    var visitedHashes: Set<UInt> = []
    var structCounts: [String: Int] = [:]
    var usedInPass: Set<String> = []
    var didPruneWebArea = false
    let q = query?.lowercased()
    let hasQueryFilter = (q != nil && !q!.isEmpty)
    let rootAttrs = readBatchedAttrs(root)
    let hasRootBounds = rootAttrs.w > 40 && rootAttrs.h > 40
    let visibleClipRect = CGRect(
        x: Double(rootAttrs.x) - 40.0,
        y: Double(rootAttrs.y) - 40.0,
        width: Double(rootAttrs.w) + 80.0,
        height: Double(rootAttrs.h) + 80.0
    )
    var seenStaticAtPos: Set<String> = []
    let state = EngineState.shared

    while !stack.isEmpty && records.count < maxElements && visited < 2800 {
        let el = stack.removeFirst()
        let elHash = CFHash(el)
        if !visitedHashes.insert(elHash).inserted {
            continue
        }
        visited += 1
        let attrs = readBatchedAttrs(el)
        let role = attrs.role
        if role == "menubar" || role == "menubaritem" {
            continue
        }
        if skipWebArea && role == "webarea" {
            didPruneWebArea = true
            continue
        }
        var label = !attrs.title.isEmpty ? attrs.title : attrs.desc
        if label.isEmpty && (role == "textfield" || role == "textarea" || role == "searchfield") {
            label = axString(el, "AXPlaceholderValue")
        }
        if label.isEmpty && (role == "sheet" || role == "dialog") {
            let sub = !attrs.subrole.isEmpty ? attrs.subrole : axString(el, kAXSubroleAttribute)
            label = !sub.isEmpty ? sub : role
        }
        let children = axChildren(el)
        var val = attrs.value
        if role == "textarea" && !children.isEmpty {
            let desc = collectDescendantStaticText(el, initialChildren: children)
            if !desc.text.isEmpty && (desc.staticCount > 1 || desc.text.count > val.count) {
                val = desc.text
            }
        }

        if interactiveRoles.contains(role) && (!label.isEmpty || !val.isEmpty || role == "textfield" || role == "searchfield" || role == "textarea" || role == "sheet" || role == "dialog") {
            var skipNoise = false
            if !hasQueryFilter {
                if attrs.w <= 0 && attrs.h <= 0 && role != "sheet" && role != "dialog" && role != "menuitem" {
                    skipNoise = true
                } else if hasRootBounds && (role == "statictext" || role == "row" || role == "cell") && attrs.w > 0 && attrs.h > 0 {
                    let elRect = CGRect(x: Double(attrs.x), y: Double(attrs.y), width: Double(attrs.w), height: Double(attrs.h))
                    if !elRect.intersects(visibleClipRect) {
                        skipNoise = true
                    }
                }
                if !skipNoise && role == "statictext" {
                    let dedupKey = "\(label)|\(val)|\(attrs.x / 4)|\(attrs.y / 4)"
                    if !seenStaticAtPos.insert(dedupKey).inserted {
                        skipNoise = true
                    }
                }
            }
            let matchesQuery: Bool
            if skipNoise {
                matchesQuery = false
            } else if let q = q, !q.isEmpty {
                matchesQuery = label.lowercased().contains(q) || val.lowercased().contains(q) || role.contains(q)
            } else {
                matchesQuery = true
            }
            if matchesQuery {
                let baseKey = "\(winKey)|\(role)|\(label)"
                let occ = (structCounts[baseKey] ?? 0) + 1
                structCounts[baseKey] = occ
                let structKey = "\(baseKey)#\(occ)"
                let uid = state.registerElement(el, structKey: structKey, usedInPass: &usedInPass)
                let rec = NodeRecord(
                    uid: uid,
                    structKey: structKey,
                    role: role,
                    label: label,
                    value: val,
                    enabled: attrs.enabled,
                    x: attrs.x,
                    y: attrs.y,
                    w: attrs.w,
                    h: attrs.h,
                    subrole: attrs.subrole
                )
                state.uidToRecord[uid] = rec
                records.append(rec)
                elements.append(el)
            }
        }
        if !children.isEmpty {
            if visited == 1 && children.count > 1 {
                var sheets: [AXUIElement] = []
                var others: [AXUIElement] = []
                for ch in children {
                    let cr = axString(ch, kAXRoleAttribute)
                    if cr == "AXSheet" || cr == "AXDialog" {
                        sheets.append(ch)
                    } else {
                        others.append(ch)
                    }
                }
                stack.insert(contentsOf: sheets + others, at: 0)
            } else {
                stack.insert(contentsOf: children, at: 0)
            }
        }
    }
    if persistPrunedState {
        if didPruneWebArea {
            state.prunedWebAreaWindows.insert(winKey)
        } else {
            state.prunedWebAreaWindows.remove(winKey)
        }
    }
    return (records, elements, didPruneWebArea)
}

func refreshDirtyLeavesInPlace(
    nodes: [NodeRecord],
    elements: [AXUIElement],
    dirtyHashes: Set<UInt>,
    refreshValueBearers: Bool
) -> [NodeRecord]? {
    guard !nodes.isEmpty, nodes.count == elements.count else { return nil }
    let state = EngineState.shared
    var updated = nodes
    for i in 0..<nodes.count {
        let rec = nodes[i]
        let el = elements[i]
        let h = CFHash(el)
        let shouldRefresh = dirtyHashes.contains(h)
            || (refreshValueBearers && (
                rec.role != "button"
                || rec.label.lowercased() == "clear"
                || rec.label.lowercased() == "all clear"
            ))
        if !shouldRefresh { continue }
        let attrs = readBatchedAttrs(el)
        if attrs.role.isEmpty {
            return nil
        }
        var label = !attrs.title.isEmpty ? attrs.title : attrs.desc
        if label.isEmpty && (attrs.role == "textfield" || attrs.role == "textarea" || attrs.role == "searchfield") {
            label = axString(el, "AXPlaceholderValue")
        }
        if label.isEmpty { label = rec.label }
        var val = attrs.value
        if attrs.role == "textarea" {
            let desc = collectDescendantStaticText(el)
            if !desc.text.isEmpty && (desc.staticCount > 1 || desc.text.count > val.count) {
                val = desc.text
            }
        }
        let newRec = NodeRecord(
            uid: rec.uid,
            structKey: rec.structKey,
            role: attrs.role,
            label: label,
            value: val,
            enabled: attrs.enabled,
            x: attrs.x,
            y: attrs.y,
            w: attrs.w,
            h: attrs.h,
            subrole: !attrs.subrole.isEmpty ? attrs.subrole : rec.subrole
        )
        updated[i] = newRec
        state.uidToRecord[rec.uid] = newRec
    }
    return updated
}

func isProcessAndAXAlive(_ pid: pid_t) -> Bool {
    guard pid > 0, kill(pid, 0) == 0 else { return false }
    guard let running = NSRunningApplication(processIdentifier: pid), !running.isTerminated else {
        return false
    }
    let appEl = AXUIElementCreateApplication(pid)
    var roleRef: CFTypeRef?
    return AXUIElementCopyAttributeValue(appEl, kAXRoleAttribute as CFString, &roleRef) == .success
}

@_silgen_name("_AXUIElementCreateWithRemoteToken")
func _AXUIElementCreateWithRemoteToken(_ data: CFData) -> Unmanaged<AXUIElement>?

@_silgen_name("_AXUIElementGetWindow")
func _AXUIElementGetWindow(_ element: AXUIElement, _ windowID: UnsafeMutablePointer<CGWindowID>) -> AXError

func offSpaceWindows(_ pid: pid_t) -> [AXUIElement] {
    var out: [AXUIElement] = []
    var token = Data(count: 20)
    token.replaceSubrange(0..<4, with: withUnsafeBytes(of: pid) { Data($0) })
    token.replaceSubrange(4..<8, with: withUnsafeBytes(of: Int32(0)) { Data($0) })
    token.replaceSubrange(8..<12, with: withUnsafeBytes(of: Int32(0x636f636f)) { Data($0) })
    for id in UInt64(1)..<1500 {
        token.replaceSubrange(12..<20, with: withUnsafeBytes(of: id) { Data($0) })
        if let el = _AXUIElementCreateWithRemoteToken(token as CFData)?.takeRetainedValue(),
           axString(el, kAXRoleAttribute) == "AXWindow" {
            out.append(el)
        }
    }
    return out
}

func hasReadyAXWindow(_ pid: pid_t) -> Bool {
    let appEl = AXUIElementCreateApplication(pid)
    wakeLazyAXIfNeeded(pid, appElement: appEl)
    var ref: CFTypeRef?
    var wins: [AXUIElement] = []
    if AXUIElementCopyAttributeValue(appEl, kAXWindowsAttribute as CFString, &ref) == .success,
       let wArr = ref as? [AXUIElement], !wArr.isEmpty {
        wins = wArr
    } else if AXUIElementCopyAttributeValue(appEl, kAXMainWindowAttribute as CFString, &ref) == .success,
              let mainWin = ref, axString(mainWin as! AXUIElement, kAXRoleAttribute) == "AXWindow" {
        wins = [mainWin as! AXUIElement]
    }
    if wins.isEmpty {
        wins = offSpaceWindows(pid)
    }
    return wins.contains(where: { !axChildren($0).isEmpty })
}

func findApp(nameOrBundle: String, launchIfNeeded: Bool = true) -> TargetApp? {
    let lower = nameOrBundle.lowercased()
    let state = EngineState.shared
    if let cached = state.appCache[lower] {
        if isProcessAndAXAlive(cached.pid) {
            if let cachedWin = state.cachedAppWindows["\(cached.pid)|"],
               axString(cachedWin.0, kAXRoleAttribute) == "AXWindow" {
                return cached
            }
            if hasReadyAXWindow(cached.pid) {
                return cached
            }
        }
        state.appCache.removeValue(forKey: lower)
        state.invalidateAppWindows(forPid: cached.pid)
    }

    if let infoList = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] {
        for entry in infoList {
            if let ownerName = entry[kCGWindowOwnerName as String] as? String,
               let pid = entry[kCGWindowOwnerPID as String] as? pid_t,
               ownerName.lowercased() == lower {
                let wid = (entry[kCGWindowNumber as String] as? UInt32) ?? 0
                let layer = (entry[kCGWindowLayer as String] as? Int) ?? 0
                if layer == 0 && wid != 0 && isProcessAndAXAlive(pid) {
                    let found = TargetApp(pid: pid, name: ownerName)
                    if hasReadyAXWindow(pid) || !launchIfNeeded {
                        state.appCache[lower] = found
                        return found
                    }
                }
            }
        }
    }
    let ws = NSWorkspace.shared
    if let match = ws.runningApplications.first(where: {
        (($0.localizedName?.lowercased() == lower) || ($0.bundleIdentifier?.lowercased() == lower))
            && !$0.isTerminated
    }) {
        let pid = match.processIdentifier
        if isProcessAndAXAlive(pid) && (hasReadyAXWindow(pid) || !launchIfNeeded) {
            let found = TargetApp(pid: pid, name: match.localizedName ?? nameOrBundle)
            if hasReadyAXWindow(pid) {
                state.appCache[lower] = found
            }
            return found
        }
    }
    if launchIfNeeded {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = ["-g", "-a", nameOrBundle]
        try? p.run()
        p.waitUntilExit()
        if p.terminationStatus != 0 {
            return nil
        }
        var lastFound: TargetApp?
        for _ in 0..<45 {
            Thread.sleep(forTimeInterval: 0.035)
            if let found = findApp(nameOrBundle: nameOrBundle, launchIfNeeded: false) {
                lastFound = found
                if hasReadyAXWindow(found.pid) {
                    state.appCache[lower] = found
                    return found
                }
            }
        }
        return lastFound
    }
    return nil
}

func isWindowMain(_ pid: pid_t, _ win: AXUIElement) -> Bool {
    if axString(win, kAXRoleAttribute) != "AXWindow" {
        return true
    }
    var ref: CFTypeRef?
    if AXUIElementCopyAttributeValue(win, kAXMainAttribute as CFString, &ref) == .success,
       let b = ref as? Bool {
        if b { return true }
    }
    let appEl = AXUIElementCreateApplication(pid)
    var mainRef: CFTypeRef?
    if AXUIElementCopyAttributeValue(appEl, kAXMainWindowAttribute as CFString, &mainRef) == .success,
       let m = mainRef {
        return CFHash(m as! AXUIElement) == CFHash(win)
    }
    var winsRef: CFTypeRef?
    if AXUIElementCopyAttributeValue(appEl, kAXWindowsAttribute as CFString, &winsRef) == .success,
       let wArr = winsRef as? [AXUIElement] {
        return wArr.count <= 1
    }
    return true
}

func extractWindowWebMetadata(_ win: AXUIElement, maxNodes: Int = 120) -> String {
    var parts: [String] = []
    let doc = axString(win, kAXDocumentAttribute)
    if !doc.isEmpty { parts.append(doc) }
    let wUrl = axString(win, kAXURLAttribute)
    if !wUrl.isEmpty { parts.append(wUrl) }

    var queue: [AXUIElement] = axChildren(win)
    var visited = 0
    while !queue.isEmpty && visited < maxNodes {
        let cur = queue.removeFirst()
        visited += 1
        let rawRole = axString(cur, kAXRoleAttribute)
        let role = rawRole.hasPrefix("AX") ? String(rawRole.dropFirst(2)).lowercased() : rawRole.lowercased()
        let curUrl = axString(cur, kAXURLAttribute)
        if !curUrl.isEmpty {
            parts.append(curUrl)
        }
        if role == "webarea" {
            let t = axString(cur, kAXTitleAttribute)
            if !t.isEmpty { parts.append(t) }
        } else if role == "textfield" || role == "searchfield" || role == "combobox" {
            let v = axString(cur, kAXValueAttribute)
            if !v.isEmpty { parts.append(v) }
        }
        if visited < maxNodes {
            let ch = axChildren(cur)
            if !ch.isEmpty {
                queue.append(contentsOf: ch)
            }
        }
    }
    return parts.joined(separator: " ")
}

func collectAppWindows(_ pid: pid_t, includeOffSpace: Bool) -> [AXUIElement] {
    let appEl = AXUIElementCreateApplication(pid)
    wakeLazyAXIfNeeded(pid, appElement: appEl)
    var seen: Set<UInt> = []
    var wins: [AXUIElement] = []
    var fallbackUnknownWins: [AXUIElement] = []
    func addWin(_ w: AXUIElement, fromOffSpaceProbe: Bool = false) {
        guard axString(w, kAXRoleAttribute) == "AXWindow" else { return }
        let title = axString(w, kAXTitleAttribute)
        let subrole = axString(w, kAXSubroleAttribute)
        if fromOffSpaceProbe {
            if title.isEmpty && axChildren(w).isEmpty {
                return
            }
            if title.isEmpty && (subrole == "AXUnknown" || subrole.isEmpty) {
                let h = CFHash(w)
                if !seen.contains(h) {
                    fallbackUnknownWins.append(w)
                }
                return
            }
        }
        let h = CFHash(w)
        if !seen.contains(h) {
            seen.insert(h)
            wins.append(w)
        }
    }
    var ref: CFTypeRef?
    if AXUIElementCopyAttributeValue(appEl, kAXWindowsAttribute as CFString, &ref) == .success,
       let wArr = ref as? [AXUIElement] {
        for w in wArr { addWin(w) }
    }
    if AXUIElementCopyAttributeValue(appEl, kAXMainWindowAttribute as CFString, &ref) == .success,
       let mainWin = ref {
        addWin(mainWin as! AXUIElement)
    }
    if AXUIElementCopyAttributeValue(appEl, kAXFocusedWindowAttribute as CFString, &ref) == .success,
       let focWin = ref {
        addWin(focWin as! AXUIElement)
    }
    if includeOffSpace || wins.isEmpty || !wins.contains(where: { !axChildren($0).isEmpty }) {
        for w in offSpaceWindows(pid) {
            addWin(w, fromOffSpaceProbe: true)
        }
    }
    if wins.isEmpty && !fallbackUnknownWins.isEmpty {
        for w in fallbackUnknownWins {
            let h = CFHash(w)
            if !seen.contains(h) {
                seen.insert(h)
                wins.append(w)
            }
        }
    }
    return wins
}

func describeAvailableWindows(_ pid: pid_t, _ wins: [AXUIElement]) -> String {
    if wins.isEmpty { return "none" }
    return wins.enumerated().map { (idx, w) in
        let title = axString(w, kAXTitleAttribute)
        let mainTag = isWindowMain(pid, w) ? " [main]" : ""
        return "[\(idx + 1)] \"\(title)\"\(mainTag)"
    }.joined(separator: ", ")
}

func extractUrlHost(_ raw: String) -> String? {
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    guard !trimmed.isEmpty else { return nil }
    if let u = URL(string: trimmed), let h = u.host, !h.isEmpty {
        return h.hasPrefix("www.") ? String(h.dropFirst(4)) : h
    }
    if !trimmed.contains("://") && (trimmed.contains("/") || trimmed.contains(".")),
       let u = URL(string: "https://" + trimmed),
       let h = u.host, !h.isEmpty, h.contains(".") {
        return h.hasPrefix("www.") ? String(h.dropFirst(4)) : h
    }
    return nil
}

enum WindowResolution {
    case matched(AXUIElement, String)
    case notFound(String)
}

func resolveTargetWindow(
    _ app: TargetApp,
    windowFilter: String? = nil,
    windowIndex: Int? = nil,
    urlFilter: String? = nil
) -> WindowResolution {
    let state = EngineState.shared
    let wf = windowFilter?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let uf = urlFilter?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let wfLower = wf.lowercased()
    let ufLower = uf.lowercased()
    let hasStringFilter = !wfLower.isEmpty || !ufLower.isEmpty
    let hasFilter = (windowIndex != nil) || hasStringFilter
    let cacheKey: String
    if let idx = windowIndex {
        cacheKey = "\(app.pid)|idx:\(idx)"
    } else if hasStringFilter {
        cacheKey = "\(app.pid)|win:\(wfLower)|url:\(ufLower)"
    } else {
        cacheKey = "\(app.pid)|"
    }

    func windowMatches(_ win: AXUIElement, allowHostFallback: Bool) -> Bool {
        let titleLower = axString(win, kAXTitleAttribute).lowercased()
        var metaLower: String?
        func getMeta() -> String {
            if let m = metaLower { return m }
            let computed = extractWindowWebMetadata(win).lowercased()
            metaLower = computed
            return computed
        }
        if !wfLower.isEmpty {
            var wfOk = titleLower.contains(wfLower) || getMeta().contains(wfLower)
            if !wfOk && allowHostFallback, let host = extractUrlHost(wfLower) {
                wfOk = titleLower.contains(host) || getMeta().contains(host)
            }
            if !wfOk { return false }
        }
        if !ufLower.isEmpty {
            var ufOk = getMeta().contains(ufLower) || titleLower.contains(ufLower)
            if !ufOk && allowHostFallback, let host = extractUrlHost(ufLower) {
                ufOk = getMeta().contains(host) || titleLower.contains(host)
            }
            if !ufOk { return false }
        }
        return true
    }

    if let cached = state.cachedAppWindows[cacheKey] {
        if axString(cached.0, kAXRoleAttribute) == "AXWindow" {
            let liveTitle = axString(cached.0, kAXTitleAttribute)
            let filterStillMatches = !hasStringFilter
                || windowMatches(cached.0, allowHostFallback: true)
            if filterStillMatches && (!state.isStructurallyDirty(app.pid) || !axChildren(cached.0).isEmpty) {
                let effectiveTitle = liveTitle.isEmpty ? cached.1 : liveTitle
                return .matched(cached.0, effectiveTitle)
            }
        }
        state.cachedAppWindows.removeValue(forKey: cacheKey)
    }

    let appEl = AXUIElementCreateApplication(app.pid)
    wakeLazyAXIfNeeded(app.pid, appElement: appEl)
    var wins = collectAppWindows(app.pid, includeOffSpace: false)

    if let idx = windowIndex {
        if idx < 1 || idx > wins.count {
            wins = collectAppWindows(app.pid, includeOffSpace: true)
        }
        guard idx >= 1 && idx <= wins.count else {
            let avail = describeAvailableWindows(app.pid, wins)
            return .notFound("Error: window index \(idx) out of range for \(app.name) (available windows: \(avail))")
        }
        let chosen = wins[idx - 1]
        let wTitle = axString(chosen, kAXTitleAttribute)
        let res = (chosen, wTitle.isEmpty ? app.name : wTitle)
        state.cachedAppWindows[cacheKey] = res
        return .matched(res.0, res.1)
    }

    if hasStringFilter {
        func findMatch(in list: [AXUIElement], allowHostFallback: Bool) -> AXUIElement? {
            if let nonEmpty = list.first(where: {
                windowMatches($0, allowHostFallback: allowHostFallback) && !axChildren($0).isEmpty
            }) {
                return nonEmpty
            }
            return list.first(where: {
                windowMatches($0, allowHostFallback: allowHostFallback)
            })
        }

        var matched = findMatch(in: wins, allowHostFallback: false)
        if matched == nil {
            wins = collectAppWindows(app.pid, includeOffSpace: true)
            matched = findMatch(in: wins, allowHostFallback: false)
        }
        if matched == nil && (extractUrlHost(wfLower) != nil || extractUrlHost(ufLower) != nil) {
            matched = findMatch(in: wins, allowHostFallback: true)
        }
        guard let win = matched else {
            let avail = describeAvailableWindows(app.pid, wins)
            let descFilter = (!wf.isEmpty && !uf.isEmpty)
                ? "window=\"\(wf)\" url=\"\(uf)\""
                : "\"\(!wf.isEmpty ? wf : uf)\""
            return .notFound("Error: window matching \(descFilter) not found in \(app.name) (available windows: \(avail))")
        }
        let wTitle = axString(win, kAXTitleAttribute)
        let res = (win, wTitle.isEmpty ? app.name : wTitle)
        state.cachedAppWindows[cacheKey] = res
        return .matched(res.0, res.1)
    }

    if !wins.isEmpty {
        let first = wins.first(where: { isWindowMain(app.pid, $0) && !axChildren($0).isEmpty })
            ?? wins.first(where: { !axChildren($0).isEmpty })
            ?? wins[0]
        let wTitle = axString(first, kAXTitleAttribute)
        let res = (first, wTitle.isEmpty ? app.name : wTitle)
        if !hasFilter {
            state.cachedAppWindows[cacheKey] = res
        }
        return .matched(res.0, res.1)
    }
    return .matched(appEl, app.name)
}

func appendNodeBoxes(_ lines: [String], nodes: [NodeRecord]) -> [String] {
    var byUid: [String: NodeRecord] = [:]
    for n in nodes where byUid[n.uid] == nil { byUid[n.uid] = n }
    return lines.map { line in
        var body = Substring(line)
        if body.hasPrefix("+ ") || body.hasPrefix("~ ") || body.hasPrefix("- ") { body = body.dropFirst(2) }
        guard let uid = body.split(separator: " ", maxSplits: 1).first, let n = byUid[String(uid)] else { return line }
        return line + " box=\(n.x),\(n.y),\(n.w),\(n.h)"
    }
}

func computeUidDiff(oldNodes: [NodeRecord], newNodes: [NodeRecord]) -> [String] {
    var oldByUid: [String: NodeRecord] = [:]
    for n in oldNodes { oldByUid[n.uid] = n }
    var newByUid: [String: NodeRecord] = [:]
    for n in newNodes { newByUid[n.uid] = n }

    var delta: [String] = []
    for old in oldNodes where newByUid[old.uid] == nil {
        delta.append("- \(old.compactLine)")
    }
    for cur in newNodes {
        if let prev = oldByUid[cur.uid] {
            if prev.bodyWithoutUid != cur.bodyWithoutUid {
                if prev.role == cur.role && prev.label != cur.label && cur.value.isEmpty {
                    delta.append("~ \(cur.uid) \(cur.role) \"\(prev.label)\" -> \"\(cur.label)\"")
                } else if prev.value != cur.value {
                    delta.append("~ \(cur.uid) \(cur.role) \"\(cur.label)\" val=\"\(prev.value)\" -> val=\"\(cur.value)\"")
                } else {
                    delta.append("~ \(cur.compactLine)")
                }
            }
        } else {
            delta.append("+ \(cur.compactLine)")
        }
    }
    return delta
}

let keyMap: [String: CGKeyCode] = [
    "return": 36, "enter": 76, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "clear": 71, "up": 126, "down": 125, "left": 123, "right": 124,
    "0": 29, "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26, "8": 28, "9": 25,
    "a": 0, "b": 11, "c": 8, "d": 2, "e": 14, "f": 3, "g": 5, "h": 4, "i": 34, "j": 38,
    "k": 40, "l": 37, "m": 46, "n": 45, "o": 31, "p": 35, "q": 12, "r": 15, "s": 1, "t": 17,
    "u": 32, "v": 9, "w": 13, "x": 7, "y": 16, "z": 6,
    "+": 24, "=": 24, "-": 27, "*": 67, "/": 44, ".": 47
]

func postKeyChordToPid(_ pid: pid_t, chord: String) {
    let parts = chord.lowercased().split(separator: "+").map { String($0).trimmingCharacters(in: .whitespaces) }
    var flags: CGEventFlags = []
    var mainKey: CGKeyCode?
    for p in parts {
        switch p {
        case "cmd", "command", "super", "meta": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "alt", "opt", "option": flags.insert(.maskAlternate)
        case "ctrl", "control": flags.insert(.maskControl)
        default: mainKey = keyMap[p]
        }
    }
    guard let code = mainKey,
          let down = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true),
          let up = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false) else { return }
    down.flags = flags
    up.flags = flags
    down.postToPid(pid)
    up.postToPid(pid)
}

func postBatchedUnicodeTextToPid(_ pid: pid_t, text: String) {
    let utf16 = Array(text.utf16)
    let chunkSize = 16
    var idx = 0
    while idx < utf16.count {
        let end = min(idx + chunkSize, utf16.count)
        var slice = Array(utf16[idx..<end])
        if let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true),
           let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false) {
            down.keyboardSetUnicodeString(stringLength: slice.count, unicodeString: &slice)
            up.keyboardSetUnicodeString(stringLength: slice.count, unicodeString: &slice)
            down.postToPid(pid)
            up.postToPid(pid)
        }
        idx = end
    }
}

func postBackgroundClickToPid(_ pid: pid_t, x: Int, y: Int) -> Bool {
    let pt = CGPoint(x: Double(x), y: Double(y))
    guard let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left),
          let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) else {
        return false
    }
    down.postToPid(pid)
    up.postToPid(pid)
    return true
}

func isContinuityStreamApp(_ app: TargetApp) -> Bool {
    if app.name.lowercased() == "iphone mirroring" { return true }
    return NSRunningApplication(processIdentifier: app.pid)?.bundleIdentifier == "com.apple.ScreenContinuity"
}

func continuityNavigationMenuPath(for chord: String) -> [String]? {
    let parts = chord
        .trimmingCharacters(in: .whitespacesAndNewlines)
        .lowercased()
        .split(separator: "+")
        .map { String($0).trimmingCharacters(in: .whitespaces) }
        .filter { !$0.isEmpty }
    if parts.count == 1 {
        switch parts[0] {
        case "home", "homescreen": return ["View", "Home Screen"]
        case "appswitcher", "switcher": return ["View", "App Switcher"]
        case "spotlight": return ["View", "Spotlight"]
        default: return nil
        }
    }
    if parts.count == 2 {
        let mod = parts[0]
        let key = parts[1]
        if mod == "cmd" || mod == "command" || mod == "super" || mod == "meta" {
            switch key {
            case "1": return ["View", "Home Screen"]
            case "2": return ["View", "App Switcher"]
            case "3": return ["View", "Spotlight"]
            default: return nil
            }
        }
    }
    return nil
}

func shouldUpdateWindowBaseline(
    hasQuery: Bool,
    currentNodesEmpty: Bool,
    continuityMode: Bool,
    hasLiveOCR: Bool
) -> Bool {
    guard !hasQuery else { return false }
    return !currentNodesEmpty || (continuityMode && hasLiveOCR)
}

func continuityWindowIsFrontmost(pid: pid_t) -> Bool {
    if NSRunningApplication(processIdentifier: pid)?.isActive == true {
        return true
    }
    return NSWorkspace.shared.frontmostApplication?.processIdentifier == pid
}

struct ContinuityKeyEventSpec: Equatable {
    let virtualKey: CGKeyCode
    let isKeyDown: Bool
    let isFlagsChanged: Bool
    let flagsRaw: UInt64
}

func continuityModifierSequence(for flags: CGEventFlags) -> [(keyCode: CGKeyCode, flagBits: UInt64)] {
    var seq: [(CGKeyCode, UInt64)] = []
    if flags.contains(.maskControl) {
        seq.append((59, CGEventFlags.maskControl.rawValue | 0x00000001))
    }
    if flags.contains(.maskAlternate) {
        seq.append((58, CGEventFlags.maskAlternate.rawValue | 0x00000020))
    }
    if flags.contains(.maskShift) {
        seq.append((56, CGEventFlags.maskShift.rawValue | 0x00000002))
    }
    if flags.contains(.maskCommand) {
        seq.append((55, CGEventFlags.maskCommand.rawValue | 0x00000008))
    }
    return seq
}

func buildContinuityKeyEventPlan(code: CGKeyCode, flags: CGEventFlags) -> [ContinuityKeyEventSpec] {
    let mods = continuityModifierSequence(for: flags)
    var plan: [ContinuityKeyEventSpec] = []
    var runningBits: UInt64 = 0
    for m in mods {
        runningBits |= m.flagBits
        plan.append(ContinuityKeyEventSpec(
            virtualKey: m.keyCode,
            isKeyDown: true,
            isFlagsChanged: true,
            flagsRaw: runningBits
        ))
    }
    plan.append(ContinuityKeyEventSpec(
        virtualKey: code,
        isKeyDown: true,
        isFlagsChanged: false,
        flagsRaw: runningBits
    ))
    plan.append(ContinuityKeyEventSpec(
        virtualKey: code,
        isKeyDown: false,
        isFlagsChanged: false,
        flagsRaw: runningBits
    ))
    for m in mods.reversed() {
        runningBits &= ~m.flagBits
        plan.append(ContinuityKeyEventSpec(
            virtualKey: m.keyCode,
            isKeyDown: false,
            isFlagsChanged: true,
            flagsRaw: runningBits
        ))
    }
    return plan
}

private let continuityOverlayStatusSubstrings: [String] = [
    "iphone in use",
    "iphone is in use",
    "iphone is currently being used",
    "ended due to iphone use",
    "iphone mirroring ended",
    "iphone mirroring paused",
    "lock your iphone to connect",
    "unable to connect",
    "connection interrupted",
    "waiting for iphone",
    "unlock your iphone",
    "unlock iphone",
    "connect to iphone",
    "authentication required",
]

private let continuityOverlayActionLabels: Set<String> = [
    "connect",
    "try again",
    "try again…",
    "reconnect",
]

func isContinuityStatusOverlayNode(_ node: NodeRecord) -> Bool {
    let text = (node.label.isEmpty ? node.value : node.label)
        .trimmingCharacters(in: .whitespacesAndNewlines)
        .lowercased()
    guard !text.isEmpty else { return false }
    if continuityOverlayActionLabels.contains(text) {
        return node.role == "button" || node.role == "statictext"
    }
    return continuityOverlayStatusSubstrings.contains(where: { text.contains($0) })
}

func continuityOverlayStatusReason(from texts: [String]) -> String? {
    let rawClean = texts
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    guard !rawClean.isEmpty else { return nil }
    for line in rawClean {
        let low = line.lowercased()
        if continuityOverlayStatusSubstrings.contains(where: { low.contains($0) }) {
            return line
        }
    }
    let hasActiveUI = rawClean.contains { line in
        let low = line.lowercased()
        return low != "iphone mirroring" && !continuityOverlayActionLabels.contains(low)
    }
    if !hasActiveUI {
        return rawClean.joined(separator: " / ")
    }
    return nil
}

func ocrShowsContinuityStatusOverlay(_ ocrTexts: [String]) -> Bool {
    let cleaned = ocrTexts
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
        .filter { !$0.isEmpty }
    guard !cleaned.isEmpty else { return true }
    return continuityOverlayStatusReason(from: ocrTexts) != nil
}

func resolveRelativePoint(frame: CGRect, rx: Double, ry: Double) -> (x: Int, y: Int) {
    let cx = min(max(rx, 0.0), 1.0)
    let cy = min(max(ry, 0.0), 1.0)
    let px = Int((Double(frame.origin.x) + cx * Double(frame.width)).rounded())
    let py = Int((Double(frame.origin.y) + cy * Double(frame.height)).rounded())
    return (px, py)
}

func computeSwipeEndpoints(frame: CGRect, direction: String, distance: Double? = nil) -> (fromX: Int, fromY: Int, toX: Int, toY: Int)? {
    let dir = direction.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let cx = Double(frame.origin.x) + Double(frame.width) * 0.5
    let cy = Double(frame.origin.y) + Double(frame.height) * 0.5
    switch dir {
    case "up":
        let span = min(max(distance ?? 0.56, 0.15), 0.85) * Double(frame.height)
        return (Int(cx.rounded()), Int((cy + span * 0.5).rounded()), Int(cx.rounded()), Int((cy - span * 0.5).rounded()))
    case "down":
        let span = min(max(distance ?? 0.56, 0.15), 0.85) * Double(frame.height)
        return (Int(cx.rounded()), Int((cy - span * 0.5).rounded()), Int(cx.rounded()), Int((cy + span * 0.5).rounded()))
    case "left":
        let span = min(max(distance ?? 0.66, 0.15), 0.85) * Double(frame.width)
        return (Int((cx + span * 0.5).rounded()), Int(cy.rounded()), Int((cx - span * 0.5).rounded()), Int(cy.rounded()))
    case "right":
        let span = min(max(distance ?? 0.66, 0.15), 0.85) * Double(frame.width)
        return (Int((cx - span * 0.5).rounded()), Int(cy.rounded()), Int((cx + span * 0.5).rounded()), Int(cy.rounded()))
    default:
        return nil
    }
}

func formatOCRDiffSummary(oldTexts: [String], newTexts: [String]) -> (unchanged: Bool, added: Int, removed: Int) {
    if oldTexts == newTexts {
        return (true, 0, 0)
    }
    var oldCounts: [String: Int] = [:]
    for t in oldTexts { oldCounts[t, default: 0] += 1 }
    var newCounts: [String: Int] = [:]
    for t in newTexts { newCounts[t, default: 0] += 1 }
    var added = 0
    var removed = 0
    for (k, nv) in newCounts {
        let ov = oldCounts[k, default: 0]
        if nv > ov { added += nv - ov }
    }
    for (k, ov) in oldCounts {
        let nv = newCounts[k, default: 0]
        if ov > nv { removed += ov - nv }
    }
    return (false, added, removed)
}

func filterStaleContinuityOverlayNodes(
    nodes: [NodeRecord],
    elements: [AXUIElement],
    ocrTexts: [String]
) -> ([NodeRecord], [AXUIElement]) {
    guard nodes.contains(where: isContinuityStatusOverlayNode) else {
        return (nodes, elements)
    }
    guard !ocrShowsContinuityStatusOverlay(ocrTexts) else {
        return (nodes, elements)
    }
    var keptNodes: [NodeRecord] = []
    var keptElements: [AXUIElement] = []
    for (idx, node) in nodes.enumerated() {
        if isContinuityStatusOverlayNode(node) {
            continue
        }
        keptNodes.append(node)
        if idx < elements.count {
            keptElements.append(elements[idx])
        }
    }
    return (keptNodes, keptElements)
}

func quartzWindowInfo(pid: pid_t, windowID: CGWindowID) -> (onscreen: Bool, bounds: CGRect?) {
    guard let infoList = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] else {
        return (false, nil)
    }
    if windowID != kCGNullWindowID {
        for entry in infoList {
            let wid = (entry[kCGWindowNumber as String] as? UInt32) ?? 0
            if wid == windowID {
                let onscreen = (entry[kCGWindowIsOnscreen as String] as? NSNumber)?.boolValue ?? false
                let rect: CGRect?
                if let bDict = entry[kCGWindowBounds as String] as? NSDictionary {
                    rect = CGRect(dictionaryRepresentation: bDict)
                } else {
                    rect = nil
                }
                return (onscreen, rect)
            }
        }
    }
    var fallbackBounds: CGRect?
    for entry in infoList {
        let ownerPid = (entry[kCGWindowOwnerPID as String] as? pid_t) ?? 0
        let layer = (entry[kCGWindowLayer as String] as? Int) ?? 0
        guard ownerPid == pid && layer == 0,
              let bDict = entry[kCGWindowBounds as String] as? NSDictionary,
              let r = CGRect(dictionaryRepresentation: bDict),
              r.width > 80 && r.height > 60 else { continue }
        let onscreen = (entry[kCGWindowIsOnscreen as String] as? NSNumber)?.boolValue ?? false
        if onscreen {
            return (true, r)
        }
        if fallbackBounds == nil {
            fallbackBounds = r
        }
    }
    return (false, fallbackBounds)
}

final class ContinuityHIDSession {
    let app: TargetApp
    let rootWin: AXUIElement
    let reportedOrigin: (x: Int, y: Int)
    private var settledOrigin: (x: Int, y: Int)
    private var activated = false
    private var prevFrontmostPid: pid_t?
    private var savedCursorTopLeft: CGPoint?
    private let src = CGEventSource(stateID: .privateState)

    init(app: TargetApp, rootWin: AXUIElement, reportedOrigin: (x: Int, y: Int)) {
        self.app = app
        self.rootWin = rootWin
        self.reportedOrigin = reportedOrigin
        self.settledOrigin = reportedOrigin
        self.src?.localEventsSuppressionInterval = 0.0
    }

    var currentSettledOrigin: (x: Int, y: Int) {
        return settledOrigin
    }

    func translate(_ x: Int, _ y: Int) -> CGPoint {
        let tx = settledOrigin.x + (x - reportedOrigin.x)
        let ty = settledOrigin.y + (y - reportedOrigin.y)
        return CGPoint(x: Double(tx), y: Double(ty))
    }

    private func activateAndUnhideWindow(viaWorkspace: Bool = false) {
        let axApp = AXUIElementCreateApplication(app.pid)
        _ = AXUIElementSetAttributeValue(rootWin, kAXMinimizedAttribute as CFString, kCFBooleanFalse)
        _ = AXUIElementSetAttributeValue(axApp, kAXHiddenAttribute as CFString, kCFBooleanFalse)
        if let running = NSRunningApplication(processIdentifier: app.pid) {
            if running.isHidden {
                _ = running.unhide()
            }
            if #available(macOS 14.0, *) {
                _ = running.activate(options: .activateAllWindows)
            } else {
                _ = running.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
            }
            if viaWorkspace, let bundleURL = running.bundleURL {
                let cfg = NSWorkspace.OpenConfiguration()
                cfg.activates = true
                cfg.hides = false
                NSWorkspace.shared.openApplication(at: bundleURL, configuration: cfg, completionHandler: nil)
            }
        }
        _ = AXUIElementSetAttributeValue(axApp, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
        _ = AXUIElementPerformAction(rootWin, kAXRaiseAction as CFString)
    }

    func ensureReady() {
        let initialQInfo = quartzWindowInfo(pid: app.pid, windowID: app.windowID)
        let initiallyFrontmost = continuityWindowIsFrontmost(pid: app.pid)
        if activated && initialQInfo.onscreen && initiallyFrontmost {
            if let b = initialQInfo.bounds, b.width > 40 {
                settledOrigin = (x: Int(b.origin.x), y: Int(b.origin.y))
            }
            return
        }
        if !activated {
            activated = true
            let mouse = NSEvent.mouseLocation
            let mainH = NSScreen.screens.first?.frame.height ?? 1440
            savedCursorTopLeft = CGPoint(x: mouse.x, y: mainH - mouse.y)
            if let front = NSWorkspace.shared.frontmostApplication, front.processIdentifier != app.pid {
                prevFrontmostPid = front.processIdentifier
            }
        }
        let startedOffscreen = !initialQInfo.onscreen
        if initiallyFrontmost && initialQInfo.onscreen, let b = initialQInfo.bounds, b.width > 40 {
            settledOrigin = (x: Int(b.origin.x), y: Int(b.origin.y))
            return
        }
        // On macOS 14+, NSWorkspace.openApplication(activates: true) reliably activates background
        // apps even when the window is already onscreen, preventing WindowServer from swallowing
        // the first Continuity HID click just to focus the window.
        activateAndUnhideWindow(viaWorkspace: startedOffscreen || !initiallyFrontmost)
        var prev = readBatchedAttrs(rootWin)
        var stableTicks = 0
        var didChromeFocusClick = false
        let maxTicks = startedOffscreen ? 28 : 18
        for tick in 0..<maxTicks {
            usleep(35_000)
            let qInfo = quartzWindowInfo(pid: app.pid, windowID: app.windowID)
            let isFront = continuityWindowIsFrontmost(pid: app.pid)
            let cur = readBatchedAttrs(rootWin)
            if !qInfo.onscreen {
                stableTicks = 0
                prev = cur
                if tick == 6 {
                    activateAndUnhideWindow(viaWorkspace: true)
                } else if tick == 14 {
                    activateAndUnhideWindow(viaWorkspace: false)
                }
                continue
            }
            let curX = cur.w > 0 ? cur.x : Int(qInfo.bounds?.origin.x ?? CGFloat(cur.x))
            let curY = cur.w > 0 ? cur.y : Int(qInfo.bounds?.origin.y ?? CGFloat(cur.y))
            let curW = cur.w > 0 ? cur.w : Int(qInfo.bounds?.width ?? 0)
            let prevX = prev.w > 0 ? prev.x : curX
            let prevY = prev.w > 0 ? prev.y : curY
            if !isFront {
                stableTicks = 0
                prev = cur
                if tick == 4 {
                    activateAndUnhideWindow(viaWorkspace: true)
                } else if tick == 8 && !didChromeFocusClick && curW > 40 {
                    didChromeFocusClick = true
                    let focusPt = CGPoint(x: Double(curX + curW / 2), y: Double(curY + 8))
                    CGWarpMouseCursorPosition(focusPt)
                    CGAssociateMouseAndMouseCursorPosition(1)
                    usleep(20_000)
                    if let d = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: focusPt, mouseButton: .left),
                       let u = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: focusPt, mouseButton: .left) {
                        d.post(tap: .cghidEventTap)
                        usleep(30_000)
                        u.post(tap: .cghidEventTap)
                    }
                }
                continue
            }
            if curX == prevX && curY == prevY {
                stableTicks += 1
                let requiredStable = initiallyFrontmost ? 2 : 3
                if stableTicks >= requiredStable {
                    settledOrigin = (x: curX, y: curY)
                    if !initiallyFrontmost {
                        usleep(80_000)
                    }
                    return
                }
            } else {
                stableTicks = 0
            }
            prev = cur
        }
        let finalQInfo = quartzWindowInfo(pid: app.pid, windowID: app.windowID)
        if prev.w > 0 {
            settledOrigin = (x: prev.x, y: prev.y)
        } else if let b = finalQInfo.bounds {
            settledOrigin = (x: Int(b.origin.x), y: Int(b.origin.y))
        }
    }

    func click(x: Int, y: Int) {
        ensureReady()
        let pt = translate(x, y)
        CGWarpMouseCursorPosition(pt)
        CGAssociateMouseAndMouseCursorPosition(1)
        usleep(35_000)
        CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(25_000)
        if let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left),
           let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) {
            down.setIntegerValueField(.mouseEventClickState, value: 1)
            up.setIntegerValueField(.mouseEventClickState, value: 1)
            down.post(tap: .cghidEventTap)
            usleep(70_000)
            up.post(tap: .cghidEventTap)
            usleep(120_000)
        }
    }

    func longPress(x: Int, y: Int, durationMs: Int = 650) {
        ensureReady()
        let holdMs = min(max(durationMs, 150), 5000)
        let pt = translate(x, y)
        CGWarpMouseCursorPosition(pt)
        CGAssociateMouseAndMouseCursorPosition(1)
        usleep(35_000)
        CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(25_000)
        if let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left),
           let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) {
            down.setIntegerValueField(.mouseEventClickState, value: 1)
            up.setIntegerValueField(.mouseEventClickState, value: 1)
            down.post(tap: .cghidEventTap)
            usleep(UInt32(holdMs) * 1000)
            up.post(tap: .cghidEventTap)
            usleep(140_000)
        }
    }

    func scroll(x: Int, y: Int, dx: Int, dy: Int) {
        ensureReady()
        let pt = translate(x, y)
        CGWarpMouseCursorPosition(pt)
        CGAssociateMouseAndMouseCursorPosition(1)
        usleep(30_000)
        CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(20_000)
        let mag = max(abs(dx), abs(dy))
        let steps = max(5, min(16, mag / 65))
        let stepDy = dy == 0 ? Int32(0) : Int32(dy / steps != 0 ? dy / steps : (dy > 0 ? 1 : -1))
        let stepDx = dx == 0 ? Int32(0) : Int32(dx / steps != 0 ? dx / steps : (dx > 0 ? 1 : -1))
        for _ in 0..<steps {
            if let ev = CGEvent(scrollWheelEvent2Source: src, units: .pixel, wheelCount: 2, wheel1: stepDy, wheel2: stepDx, wheel3: 0) {
                ev.location = pt
                ev.post(tap: .cghidEventTap)
            }
            usleep(18_000)
        }
        usleep(120_000)
    }

    func drag(fromX: Int, fromY: Int, toX: Int, toY: Int, durationMs: Int = 220) {
        ensureReady()
        let clampedMs = min(max(durationMs, 80), 2500)
        let start = translate(fromX, fromY)
        let end = translate(toX, toY)
        CGWarpMouseCursorPosition(start)
        CGAssociateMouseAndMouseCursorPosition(1)
        usleep(30_000)
        CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: start, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(25_000)
        CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: start, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(50_000)
        let segments = max(8, min(24, clampedMs / 20))
        let segSleepUs = UInt32(max(10, clampedMs / segments) * 1000)
        for s in 1...segments {
            let t = Double(s) / Double(segments)
            let p = CGPoint(x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t)
            CGWarpMouseCursorPosition(p)
            CGEvent(mouseEventSource: src, mouseType: .leftMouseDragged, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
            usleep(segSleepUs)
        }
        CGWarpMouseCursorPosition(end)
        CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: end, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(120_000)
    }

    private func postKeyPlan(_ plan: [ContinuityKeyEventSpec], isChord: Bool = false) {
        for spec in plan {
            guard let ev = CGEvent(
                keyboardEventSource: src,
                virtualKey: spec.virtualKey,
                keyDown: spec.isKeyDown
            ) else { continue }
            if spec.isFlagsChanged {
                ev.type = .flagsChanged
            }
            ev.flags = CGEventFlags(rawValue: spec.flagsRaw)
            ev.post(tap: .cghidEventTap)
            if spec.isFlagsChanged {
                // Continuity HID bridges modifier state asynchronously; chords (e.g. Cmd+A)
                // need a wider settle margin so Command latches before the key event arrives.
                usleep(spec.isKeyDown ? (isChord ? 55_000 : 20_000) : (isChord ? 30_000 : 20_000))
            } else {
                usleep(spec.isKeyDown ? (isChord ? 35_000 : 14_000) : (isChord ? 40_000 : 16_000))
            }
        }
    }

    func keyChord(_ chord: String) {
        ensureReady()
        let parts = chord.lowercased().split(separator: "+").map { String($0).trimmingCharacters(in: .whitespaces) }
        var flags: CGEventFlags = []
        var mainKey: CGKeyCode?
        for p in parts {
            switch p {
            case "cmd", "command", "super", "meta": flags.insert(.maskCommand)
            case "shift": flags.insert(.maskShift)
            case "alt", "opt", "option": flags.insert(.maskAlternate)
            case "ctrl", "control": flags.insert(.maskControl)
            default: mainKey = keyMap[p]
            }
        }
        guard let code = mainKey else { return }
        postKeyPlan(buildContinuityKeyEventPlan(code: code, flags: flags), isChord: true)
    }

    func typeText(_ text: String) {
        ensureReady()
        let shiftChars: [Character: CGKeyCode] = [
            "?": 44, "!": 18, "@": 19, "#": 20, "$": 21, "%": 23, "^": 22, "&": 26, "*": 28, "(": 25, ")": 29,
            "_": 27, "+": 24, ":": 41, "\"": 39, "<": 43, ">": 47, "~": 50, "{": 33, "}": 30, "|": 42
        ]
        let plainPunct: [Character: CGKeyCode] = [
            " ": 49, "-": 27, "=": 24, ";": 41, "'": 39, ",": 43, ".": 47, "/": 44,
            "`": 50, "[": 33, "]": 30, "\\": 42, "\n": 36, "\t": 48
        ]
        for ch in text {
            let lower = String(ch).lowercased()
            if let sc = shiftChars[ch] {
                postKeyPlan(buildContinuityKeyEventPlan(code: sc, flags: .maskShift), isChord: false)
            } else if let pc = plainPunct[ch] {
                postKeyPlan(buildContinuityKeyEventPlan(code: pc, flags: []), isChord: false)
            } else if let kc = keyMap[lower] {
                let keyFlags: CGEventFlags = ch.isUppercase ? .maskShift : []
                postKeyPlan(buildContinuityKeyEventPlan(code: kc, flags: keyFlags), isChord: false)
            } else {
                var u16 = Array(String(ch).utf16)
                if let d = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: true),
                   let u = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: false) {
                    d.flags = []
                    u.flags = []
                    d.keyboardSetUnicodeString(stringLength: u16.count, unicodeString: &u16)
                    u.keyboardSetUnicodeString(stringLength: u16.count, unicodeString: &u16)
                    d.post(tap: .cghidEventTap); usleep(15_000)
                    u.post(tap: .cghidEventTap); usleep(20_000)
                }
            }
        }
    }

    func restore() {
        guard activated else { return }
        if let saved = savedCursorTopLeft {
            CGWarpMouseCursorPosition(saved)
            CGAssociateMouseAndMouseCursorPosition(1)
        }
        if let prevPid = prevFrontmostPid {
            if let prevApp = NSRunningApplication(processIdentifier: prevPid), !prevApp.isTerminated {
                if #available(macOS 14.0, *) {
                    _ = prevApp.activate(options: .activateAllWindows)
                } else {
                    _ = prevApp.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
                }
            }
            let axPrev = AXUIElementCreateApplication(prevPid)
            _ = AXUIElementSetAttributeValue(axPrev, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
        }
        activated = false
    }
}

func configureVisionTextRequest(_ req: VNRecognizeTextRequest, accurate: Bool) {
    req.recognitionLevel = accurate ? .accurate : .fast
    req.usesLanguageCorrection = accurate
    if accurate, #available(macOS 13.0, *) {
        req.automaticallyDetectsLanguage = true
    }
}

func performImageFileOCR(
    imagePath: String,
    clipX: Double = 0.0,
    clipY: Double = 0.0,
    clipW: Double = 0.0,
    clipH: Double = 0.0
) -> String {
    let t0 = DispatchTime.now().uptimeNanoseconds
    let url = URL(fileURLWithPath: imagePath)
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cgImg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        return "Error: unable to load image at \(imagePath)"
    }
    var ocrItems: [(text: String, x: Int, y: Int, w: Int, h: Int)] = []
    func runPass(level: VNRequestTextRecognitionLevel) {
        ocrItems.removeAll()
        let req = VNRecognizeTextRequest { request, _ in
            guard let results = request.results as? [VNRecognizedTextObservation] else { return }
            for obs in results.prefix(80) {
                if let top = obs.topCandidates(1).first {
                    let text = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty {
                        let bbox = obs.boundingBox
                        let w = clipW > 0 ? clipW : Double(cgImg.width)
                        let h = clipH > 0 ? clipH : Double(cgImg.height)
                        let rx = Int(round(clipX + Double(bbox.midX) * w))
                        let ry = Int(round(clipY + (1.0 - Double(bbox.midY)) * h))
                        let rw = max(1, Int(round(Double(bbox.width) * w)))
                        let rh = max(1, Int(round(Double(bbox.height) * h)))
                        ocrItems.append((text: text, x: rx, y: ry, w: rw, h: rh))
                    }
                }
            }
        }
        configureVisionTextRequest(req, accurate: level == .accurate)
        let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
        try? handler.perform([req])
    }
    runPass(level: .fast)
    if ocrItems.isEmpty {
        runPass(level: .accurate)
    }
    let elapsedMs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1_000_000.0
    var lines = ["# image-ocr count=\(ocrItems.count) ms=\(String(format: "%.1f", elapsedMs))"]
    for (idx, item) in ocrItems.enumerated() {
        lines.append("@ocr\(idx + 1) canvas-text \"\(item.text)\" (\(item.x),\(item.y)) [\(item.w)x\(item.h)]")
    }
    return lines.joined(separator: "\n")
}

func captureAppWindowCGImage(
    app: TargetApp,
    requireExactWindow: Bool = false
) -> WindowCapture? {
    _ = CGMainDisplayID()
    if MenuBarController.shared.checkStopped() {
        return nil
    }
    if requireExactWindow && app.windowID == kCGNullWindowID {
        return nil
    }
    if #available(macOS 14.0, *), CGPreflightScreenCaptureAccess() {
        let maxAttempts = requireExactWindow ? 1 : 3
        for attempt in 0..<maxAttempts {
            if MenuBarController.shared.checkStopped() {
                return nil
            }
            var cgImage: CGImage?
            var winFrame = CGRect.zero
            var capturedWinID: CGWindowID = kCGNullWindowID
            var foundCandidate = false
            let sem = DispatchSemaphore(value: 0)
            Task {
                defer { sem.signal() }
                guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false) else { return }
                let candidates = content.windows.compactMap { w -> CaptureWindowCandidate? in
                    guard let ownerPid = w.owningApplication?.processID else { return nil }
                    return CaptureWindowCandidate(
                        windowID: w.windowID,
                        pid: ownerPid,
                        frame: w.frame,
                        isOnScreen: w.isOnScreen
                    )
                }
                guard let selected = selectCaptureWindowCandidate(
                    windows: candidates,
                    targetPid: app.pid,
                    targetWindowID: app.windowID,
                    requireExactWindow: requireExactWindow
                ), let chosenWin = content.windows.first(where: {
                    $0.windowID == selected.windowID && $0.owningApplication?.processID == selected.pid
                }) else { return }
                foundCandidate = true
                winFrame = chosenWin.frame
                capturedWinID = chosenWin.windowID
                let filter = SCContentFilter(desktopIndependentWindow: chosenWin)
                let scale = max(1.0, Double(filter.pointPixelScale))
                let cfg = SCStreamConfiguration()
                cfg.width = max(Int((Double(chosenWin.frame.width) * scale).rounded()), 300)
                cfg.height = max(Int((Double(chosenWin.frame.height) * scale).rounded()), 200)
                cfg.ignoreShadowsSingleWindow = true
                cfg.showsCursor = false
                cgImage = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
            }
            _ = sem.wait(timeout: .now() + 1.5)
            if MenuBarController.shared.checkStopped() {
                return nil
            }
            if let img = cgImage {
                return WindowCapture(image: img, frame: winFrame, windowID: capturedWinID)
            }
            if requireExactWindow && !foundCandidate {
                return nil
            }
            if attempt + 1 < maxAttempts {
                if !interruptibleSleep(ms: 120) {
                    return nil
                }
            }
        }
    }
    return nil
}

func saveAppWindowScreenshot(
    app: TargetApp,
    requestedPath: String?,
    preCaptured: WindowCapture? = nil,
    requireExactWindow: Bool = false
) -> (path: String?, w: Int, h: Int, error: String?, captured: WindowCapture?) {
    if MenuBarController.shared.checkStopped() {
        return (nil, 0, 0, userStoppedErrorMessage, nil)
    }
    let reusablePre = canReuseCachedCapture(
        cached: preCaptured,
        targetWindowID: app.windowID,
        requireExactWindow: requireExactWindow
    ) ? preCaptured : nil
    if reusablePre == nil && !CGPreflightScreenCaptureAccess() {
        return (nil, 0, 0, "Screen Recording permission not granted. Check System Settings > Privacy & Security > Screen & System Audio Recording, verify the app macOS identifies and allow it only if trusted, then restart the host or run fmu --reset", nil)
    }
    let capObj: WindowCapture?
    if let pre = reusablePre {
        capObj = pre
    } else if let fresh = captureAppWindowCGImage(app: app, requireExactWindow: requireExactWindow) {
        capObj = fresh
    } else {
        capObj = nil
    }
    guard let cap = capObj else {
        return (nil, 0, 0, "could not capture window image for app \"\(app.name)\" (pid=\(app.pid))", nil)
    }
    let img = cap.image
    let rawPath = (requestedPath ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    let destPath: String
    if !rawPath.isEmpty {
        destPath = (rawPath as NSString).expandingTildeInPath
    } else {
        let tsMs = Int(Date().timeIntervalSince1970 * 1000.0)
        destPath = "/tmp/fmu-app-screenshot-\(app.pid)-\(tsMs).png"
    }
    let destUrl = URL(fileURLWithPath: destPath).standardizedFileURL
    let parentDir = destUrl.deletingLastPathComponent().path
    try? FileManager.default.createDirectory(atPath: parentDir, withIntermediateDirectories: true)
    let rep = NSBitmapImageRep(cgImage: img)
    guard let pngData = rep.representation(using: .png, properties: [:]) else {
        return (nil, 0, 0, "failed to encode PNG for app \"\(app.name)\"", cap)
    }
    do {
        try pngData.write(to: destUrl, options: .atomic)
        return (destUrl.path, img.width, img.height, nil, cap)
    } catch {
        return (nil, 0, 0, "failed to write screenshot to \(destUrl.path): \(error.localizedDescription)", cap)
    }
}

func axTextFallback(nodes: [NodeRecord], captured: Bool, permitted: Bool) -> [String] {
    let reason: String
    if captured {
        reason = "Vision returned no text"
    } else if !permitted {
        reason = "Screen Recording denied. Check System Settings > Privacy & Security > Screen & System Audio Recording, verify the app macOS identifies and allow it only if trusted, then restart the host or run fmu --reset"
    } else {
        reason = "window capture unavailable"
    }
    let lines = nodes.prefix(60).compactMap { n -> String? in
        let text = n.label.isEmpty ? n.value : n.label
        guard !text.isEmpty, n.w > 0, n.h > 0 else { return nil }
        return "@ax-text \"\(text)\" (\(n.x + n.w / 2),\(n.y + n.h / 2))"
    }
    let source = lines.isEmpty ? "none" : "AX fallback (partial)"
    return ["[ocr: 0 pixel text blocks, source=\(source), labels=\(lines.count). \(reason)]"] + lines
}

func performWindowOCRDetailed(
    app: TargetApp,
    winKey: String? = nil,
    winTitle: String = "",
    fallbackNodes: [NodeRecord] = [],
    baselineKey: String? = nil,
    emitDiffSummary: Bool = false,
    preCaptured: WindowCapture? = nil,
    requireExactWindow: Bool = false,
    preferAccurate: Bool = false
) -> (lines: [String], liveTexts: [String], records: [NodeRecord], winFrame: CGRect, capturedWindowID: CGWindowID, disconnectReason: String?, captured: WindowCapture?) {
    var cgImage: CGImage?
    var winFrame = CGRect.zero
    var capturedWinID: CGWindowID = kCGNullWindowID
    let capturedObj: WindowCapture?
    if canReuseCachedCapture(cached: preCaptured, targetWindowID: app.windowID, requireExactWindow: requireExactWindow),
       let pre = preCaptured {
        capturedObj = pre
        capturedWinID = pre.windowID
    } else if let fresh = captureAppWindowCGImage(app: app, requireExactWindow: requireExactWindow) {
        capturedObj = fresh
        capturedWinID = fresh.windowID
    } else {
        capturedObj = nil
        capturedWinID = kCGNullWindowID
    }
    if let captured = capturedObj {
        cgImage = captured.image
        winFrame = captured.frame
    }
    var ocrLines: [String] = []
    var ocrRecords: [NodeRecord] = []
    let continuityApp = isContinuityStreamApp(app)
    let useAccurate = continuityApp || preferAccurate
    if let img = cgImage {
        let effectiveFrame = (winFrame.width > 0 && winFrame.height > 0)
            ? winFrame
            : CGRect(x: 0, y: 0, width: Double(img.width), height: Double(img.height))
        let req = VNRecognizeTextRequest { request, _ in
            guard let results = request.results as? [VNRecognizedTextObservation] else { return }
            var seq = 1
            for obs in results.prefix(80) {
                if let top = obs.topCandidates(1).first {
                    let text = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty {
                        let mapped = mapVisionBoxToWindowRect(bbox: obs.boundingBox, winFrame: effectiveFrame)
                        let uid = "@o\(seq)"
                        seq += 1
                        ocrRecords.append(NodeRecord(
                            uid: uid,
                            structKey: "ocr|\(seq)|\(text)",
                            role: "ocr",
                            label: text,
                            value: "",
                            enabled: true,
                            x: mapped.x,
                            y: mapped.y,
                            w: mapped.w,
                            h: mapped.h
                        ))
                        ocrLines.append("@ocr text \"\(text)\" (\(mapped.cx),\(mapped.cy)) [\(uid)]")
                    }
                }
            }
        }
        configureVisionTextRequest(req, accurate: useAccurate)
        let handler = VNImageRequestHandler(cgImage: img, options: [:])
        try? handler.perform([req])
    }
    if let wk = winKey {
        if winFrame.width > 0 {
            EngineState.shared.lastReportedWinOrigin[wk] = (x: Int(winFrame.origin.x), y: Int(winFrame.origin.y))
            EngineState.shared.lastReportedWinFrame[wk] = winFrame
        }
        EngineState.shared.latestOCRRecords[wk] = ocrRecords
        if !ocrRecords.isEmpty && winFrame.width > 40 && winFrame.height > 40 {
            EngineState.shared.latestOCRMeta[wk] = OCRSnapshotMeta(
                pid: app.pid,
                windowID: capturedWinID,
                winTitle: winTitle,
                frame: winFrame,
                mutatedSinceCapture: false
            )
        } else {
            EngineState.shared.latestOCRMeta.removeValue(forKey: wk)
        }
    }
    let liveTexts = ocrRecords.map { $0.label }
    let disconnectReason = continuityApp ? continuityOverlayStatusReason(from: liveTexts) : nil
    if ocrLines.isEmpty {
        let fallback = axTextFallback(nodes: fallbackNodes, captured: cgImage != nil, permitted: CGPreflightScreenCaptureAccess())
        return (fallback, [], [], winFrame, capturedWinID, nil, capturedObj)
    }
    let winTag = winFrame.width > 0
        ? " win=(\(Int(winFrame.origin.x)),\(Int(winFrame.origin.y)),\(Int(winFrame.width)),\(Int(winFrame.height)))"
        : ""
    var prefixLines: [String] = []
    if let reason = disconnectReason {
        prefixLines.append("# continuity_status=disconnected reason=\"\(reason)\"")
    }
    var bodyLines: [String]
    if emitDiffSummary, let bKey = baselineKey, !liveTexts.isEmpty {
        let prevTexts = EngineState.shared.lastOCRSummaryTexts[bKey] ?? []
        EngineState.shared.lastOCRSummaryTexts[bKey] = liveTexts
        if !prevTexts.isEmpty {
            let diff = formatOCRDiffSummary(oldTexts: prevTexts, newTexts: liveTexts)
            if diff.unchanged {
                bodyLines = ["[ocr: unchanged (\(ocrLines.count) text blocks)\(winTag)]"]
            } else {
                bodyLines = ["[ocr: \(ocrLines.count) text blocks (+\(diff.added)/-\(diff.removed))\(winTag)]"] + ocrLines
            }
        } else {
            bodyLines = ["[ocr: \(ocrLines.count) text blocks\(winTag)]"] + ocrLines
        }
    } else {
        if let bKey = baselineKey, !liveTexts.isEmpty {
            EngineState.shared.lastOCRSummaryTexts[bKey] = liveTexts
        }
        bodyLines = ["[ocr: \(ocrLines.count) text blocks\(winTag)]"] + ocrLines
    }
    return (prefixLines + bodyLines, liveTexts, ocrRecords, winFrame, capturedWinID, disconnectReason, capturedObj)
}

func performWindowOCR(app: TargetApp, winKey: String? = nil, fallbackNodes: [NodeRecord] = []) -> [String] {
    return performWindowOCRDetailed(app: app, winKey: winKey, fallbackNodes: fallbackNodes).lines
}

// MARK: - AX Blind-Spot & OCR Recovery

struct WindowCapture {
    let image: CGImage
    let frame: CGRect
    let windowID: CGWindowID
}

struct CaptureWindowCandidate: Equatable {
    let windowID: CGWindowID
    let pid: pid_t
    let frame: CGRect
    let isOnScreen: Bool
}

func makeWindowIdentityKey(
    appName: String,
    pid: pid_t,
    windowID: CGWindowID,
    winTitle: String,
    skipWebArea: Bool
) -> String {
    let widTag = windowID != kCGNullWindowID ? "w\(windowID)" : "w0"
    return "\(appName.lowercased()):p\(pid):\(widTag):\(winTitle)\(skipWebArea ? ":native" : "")"
}

func selectCaptureWindowCandidate(
    windows: [CaptureWindowCandidate],
    targetPid: pid_t,
    targetWindowID: CGWindowID,
    requireExactWindow: Bool
) -> CaptureWindowCandidate? {
    if targetWindowID != kCGNullWindowID {
        let exact = windows.first(where: {
            $0.windowID == targetWindowID
                && $0.pid == targetPid
                && $0.frame.width > 40
                && $0.frame.height > 40
        })
        if requireExactWindow {
            return exact
        }
        if let exact {
            return exact
        }
    } else if requireExactWindow {
        return nil
    }
    let pidWins = windows.filter {
        $0.pid == targetPid && $0.frame.width > 80 && $0.frame.height > 80
    }
    return pidWins.sorted { lhs, rhs in
        if lhs.isOnScreen != rhs.isOnScreen { return lhs.isOnScreen && !rhs.isOnScreen }
        return (lhs.frame.width * lhs.frame.height) > (rhs.frame.width * rhs.frame.height)
    }.first
}

func canReuseCachedCapture(
    cached: WindowCapture?,
    targetWindowID: CGWindowID,
    requireExactWindow: Bool
) -> Bool {
    guard let cached else { return false }
    if requireExactWindow {
        return targetWindowID != kCGNullWindowID && cached.windowID == targetWindowID
    }
    if targetWindowID != kCGNullWindowID && cached.windowID != kCGNullWindowID {
        return cached.windowID == targetWindowID
    }
    return true
}

struct OCRSnapshotMeta: Equatable {
    let pid: pid_t
    let windowID: CGWindowID
    let winTitle: String
    let frame: CGRect
    var mutatedSinceCapture: Bool
}

enum AXSurfaceCoverage: Equatable {
    case healthy
    case axPermissionDenied
    case prunedBrowserWebArea
    case continuityStream
    case axBlind(reason: String, chromeNodeCount: Int, contentNodeCount: Int)
}

enum OCRCacheStatus: Equatable {
    case fresh
    case missing
    case stale(reason: String)
}

enum OCRTargetMatch: Equatable {
    case matched(NodeRecord)
    case notFound
    case ambiguous(query: String, matches: [NodeRecord])
    case outOfBounds(NodeRecord)
}

enum BlindSpotFailureCause: String {
    case screenRecordingDenied = "screen_recording_denied"
    case ocrDisabledByRequest = "ocr_disabled"
    case captureUnavailable = "capture_unavailable"
    case visionNoText = "vision_no_text"
    case ocrTargetNotFound = "ocr_target_not_found"
    case duplicateAttemptSuppressed = "duplicate_attempt_suppressed"
}

func normalizeOCRLabel(_ raw: String) -> String {
    return raw
        .precomposedStringWithCanonicalMapping
        .split(whereSeparator: { $0.isWhitespace })
        .joined(separator: " ")
        .lowercased()
}

func containsNonASCII(_ raw: String) -> Bool {
    return raw.unicodeScalars.contains { !$0.isASCII }
}

func mapVisionBoxToWindowRect(bbox: CGRect, winFrame: CGRect) -> (x: Int, y: Int, w: Int, h: Int, cx: Int, cy: Int) {
    let w = Double(winFrame.width)
    let h = Double(winFrame.height)
    let cx = Int((Double(winFrame.origin.x) + Double(bbox.midX) * w).rounded())
    let cy = Int((Double(winFrame.origin.y) + (1.0 - Double(bbox.midY)) * h).rounded())
    let rw = max(8, Int((Double(bbox.width) * w).rounded()))
    let rh = max(8, Int((Double(bbox.height) * h).rounded()))
    return (x: cx - rw / 2, y: cy - rh / 2, w: rw, h: rh, cx: cx, cy: cy)
}

private let windowChromeButtonSubroles: Set<String> = [
    "axclosebutton",
    "axminimizebutton",
    "axzoombutton",
    "axfullscreenbutton",
    "axtoolbarbutton"
]

private let windowChromeButtonLabels: Set<String> = [
    "close", "close button",
    "minimize", "minimize button", "minimise", "minimise button",
    "zoom", "zoom button",
    "full screen", "full screen button", "enter full screen", "exit full screen",
    "关闭", "关闭按钮", "關閉", "關閉按鈕",
    "最小化", "最小化按钮", "最小化按鈕",
    "缩放", "縮放",
    "全屏幕", "进入全屏幕", "退出全屏幕", "全螢幕", "進入全螢幕", "退出全螢幕",
    "閉じる", "しまう", "フルスクリーン",
    "닫기", "최소화", "전체 화면"
]

func isWindowChromeNode(_ node: NodeRecord, winFrame: CGRect, winTitle: String) -> Bool {
    let lowerLabel = node.label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let lowerSubrole = node.subrole.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let hasFrame = winFrame.width > 40 && winFrame.height > 40
    let centerY = Double(node.y) + Double(node.h) / 2.0
    let inTitleBarBand = hasFrame && node.h > 0
        && centerY >= Double(winFrame.minY) - 4.0
        && centerY <= Double(winFrame.minY) + 52.0
    if node.role == "button" {
        if windowChromeButtonSubroles.contains(lowerSubrole) {
            if !hasFrame || inTitleBarBand {
                return true
            }
        }
        if inTitleBarBand && lowerSubrole.isEmpty && windowChromeButtonLabels.contains(lowerLabel) {
            let smallControl = (node.w <= 0 && node.h <= 0) || (node.w <= 48 && node.h <= 48)
            if smallControl {
                return true
            }
        }
    }
    if node.role == "statictext" && inTitleBarBand {
        let lowerTitle = winTitle.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let lowerValue = node.value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let effectiveText = !lowerLabel.isEmpty ? lowerLabel : lowerValue
        if !lowerTitle.isEmpty && effectiveText == lowerTitle {
            return true
        }
        if lowerLabel.isEmpty && lowerValue.isEmpty {
            return true
        }
    }
    return false
}

func classifyAXSurface(
    nodes: [NodeRecord],
    winFrame: CGRect,
    winTitle: String,
    axTrusted: Bool,
    prunedBrowserWebArea: Bool,
    continuityMode: Bool
) -> AXSurfaceCoverage {
    if !axTrusted {
        return .axPermissionDenied
    }
    if continuityMode {
        return .continuityStream
    }
    if prunedBrowserWebArea {
        return .prunedBrowserWebArea
    }
    if nodes.isEmpty {
        return .axBlind(reason: "empty_ax_tree", chromeNodeCount: 0, contentNodeCount: 0)
    }
    var chromeCount = 0
    var contentCount = 0
    for node in nodes {
        if isWindowChromeNode(node, winFrame: winFrame, winTitle: winTitle) {
            chromeCount += 1
        } else {
            contentCount += 1
        }
    }
    let hasSubstantialCanvas = winFrame.width >= 200 && winFrame.height >= 140
    if contentCount == 0 && chromeCount > 0 && hasSubstantialCanvas {
        return .axBlind(reason: "window_chrome_only", chromeNodeCount: chromeCount, contentNodeCount: 0)
    }
    return .healthy
}

func windowTitleChanged(expected: String, live: String) -> Bool {
    let exp = expected.trimmingCharacters(in: .whitespacesAndNewlines)
    let cur = live.trimmingCharacters(in: .whitespacesAndNewlines)
    if exp.isEmpty && cur.isEmpty {
        return false
    }
    return exp != cur
}

// AX can omit the Mirroring window number. Never substitute the first/largest
// sibling: require one visible, normal window for this PID at the live AX frame.
func liveOCRWindowID(
    pid: pid_t,
    live: (windowID: CGWindowID, title: String, frame: CGRect, alive: Bool),
    continuityMode: Bool,
    hasExplicitWindowSelector: Bool,
    windowInfo: () -> [[String: Any]]
) -> CGWindowID {
    guard live.alive else { return kCGNullWindowID }
    if live.windowID != kCGNullWindowID { return live.windowID }
    guard continuityMode, !hasExplicitWindowSelector, live.frame.width > 40, live.frame.height > 40 else {
        return kCGNullWindowID
    }
    let windows = windowInfo().filter {
        $0[kCGWindowOwnerPID as String] as? pid_t == pid && $0[kCGWindowLayer as String] as? Int == 0
    }
    guard windows.count == 1, let window = windows.first,
          window[kCGWindowIsOnscreen as String] as? Bool == true,
          let bounds = window[kCGWindowBounds as String] as? NSDictionary,
          CGRect(dictionaryRepresentation: bounds) == live.frame,
          let wid = window[kCGWindowNumber as String] as? CGWindowID else { return kCGNullWindowID }
    if let title = window[kCGWindowName as String] as? String, windowTitleChanged(expected: live.title, live: title) {
        return kCGNullWindowID
    }
    return wid
}

func evaluateOCRCacheFreshness(
    meta: OCRSnapshotMeta?,
    currentPid: pid_t,
    liveWindowID: CGWindowID,
    liveTitle: String,
    liveFrame: CGRect,
    hasRecords: Bool
) -> OCRCacheStatus {
    guard let meta, hasRecords else {
        return .missing
    }
    if meta.pid != currentPid {
        return .stale(reason: "app_restarted")
    }
    if meta.windowID == kCGNullWindowID || meta.windowID != liveWindowID {
        return .stale(reason: "window_identity_changed")
    }
    if windowTitleChanged(expected: meta.winTitle, live: liveTitle) {
        return .stale(reason: "window_title_changed")
    }
    if meta.mutatedSinceCapture {
        return .stale(reason: "mutated_since_ocr")
    }
    if liveFrame.width < 40 || liveFrame.height < 40 {
        return .stale(reason: "window_unavailable")
    }
    let dx = abs(liveFrame.origin.x - meta.frame.origin.x)
    let dy = abs(liveFrame.origin.y - meta.frame.origin.y)
    let dw = abs(liveFrame.width - meta.frame.width)
    let dh = abs(liveFrame.height - meta.frame.height)
    if dx > 4 || dy > 4 || dw > 4 || dh > 4 {
        return .stale(reason: "window_frame_changed")
    }
    return .fresh
}

func verifyLiveWindowBeforeDispatch(
    processAlive: Bool,
    capturedWindowID: CGWindowID,
    liveWindowID: CGWindowID,
    expectedTitle: String,
    liveTitle: String,
    capturedFrame: CGRect,
    liveFrame: CGRect,
    clickPoint: CGPoint
) -> String? {
    if !processAlive {
        return "app_not_alive"
    }
    if capturedWindowID == kCGNullWindowID || liveWindowID == kCGNullWindowID || capturedWindowID != liveWindowID {
        return "window_identity_changed"
    }
    if windowTitleChanged(expected: expectedTitle, live: liveTitle) {
        return "window_title_changed"
    }
    if liveFrame.width < 40 || liveFrame.height < 40 {
        return "window_unavailable"
    }
    let dx = abs(liveFrame.origin.x - capturedFrame.origin.x)
    let dy = abs(liveFrame.origin.y - capturedFrame.origin.y)
    let dw = abs(liveFrame.width - capturedFrame.width)
    let dh = abs(liveFrame.height - capturedFrame.height)
    if dx > 4 || dy > 4 || dw > 4 || dh > 4 {
        return "window_frame_changed"
    }
    if !liveFrame.insetBy(dx: -2, dy: -2).contains(clickPoint) {
        return "target_out_of_bounds"
    }
    return nil
}

func freshOCRDisprovedPriorSnapshot(
    priorRecords: [NodeRecord],
    freshRecords: [NodeRecord],
    freshCaptureSucceeded: Bool
) -> Bool {
    guard !priorRecords.isEmpty else { return false }
    if !freshCaptureSucceeded {
        return true
    }
    if priorRecords.count != freshRecords.count {
        return true
    }
    for (oldRec, newRec) in zip(priorRecords, freshRecords) {
        if normalizeOCRLabel(oldRec.label) != normalizeOCRLabel(newRec.label) {
            return true
        }
        if abs(oldRec.x - newRec.x) > 4 || abs(oldRec.y - newRec.y) > 4
            || abs(oldRec.w - newRec.w) > 4 || abs(oldRec.h - newRec.h) > 4 {
            return true
        }
    }
    return false
}

func matchAXNodeIndex(
    nodes: [NodeRecord],
    candidates: [String],
    roleFilter: String?,
    preferredRoles: Set<String>?,
    winFrame: CGRect,
    winTitle: String
) -> Int? {
    for cand in candidates {
        if let pref = preferredRoles {
            if let pos = nodes.firstIndex(where: {
                pref.contains($0.role) && $0.label.lowercased() == cand
            }) {
                return pos
            }
        }
        if let exactPos = nodes.firstIndex(where: {
            (roleFilter == nil || $0.role == roleFilter) && $0.label.lowercased() == cand
        }) {
            return exactPos
        }
        if let pref = preferredRoles {
            if let pos = nodes.firstIndex(where: {
                pref.contains($0.role) && $0.label.lowercased().contains(cand)
            }) {
                return pos
            }
        }
        if let subPos = nodes.firstIndex(where: {
            (roleFilter == nil || $0.role == roleFilter)
                && $0.label.lowercased().contains(cand)
                && !(roleFilter == nil && $0.role == "statictext" && isWindowChromeNode($0, winFrame: winFrame, winTitle: winTitle))
        }) {
            return subPos
        }
    }
    return nil
}

enum BlindSpotClickGateResult: Equatable {
    case stopped
    case matched(NodeRecord, capturedWindowID: CGWindowID, capturedFrame: CGRect)
    case liveRecheckFailed(reason: String)
    case ambiguous(query: String, matches: [NodeRecord])
    case outOfBounds(NodeRecord)
    case notFound(cause: BlindSpotFailureCause, ocrCount: Int)
}

func evaluateFreshBlindSpotClick(
    rawName: String,
    expectedTitle: String,
    priorRecords: [NodeRecord],
    isStopped: () -> Bool,
    performFreshCapture: () -> (records: [NodeRecord], winFrame: CGRect, capturedWindowID: CGWindowID, captured: Bool),
    readLiveIdentity: () -> (windowID: CGWindowID, title: String, frame: CGRect, alive: Bool)
) -> (result: BlindSpotClickGateResult, disprovedPriorSnapshot: Bool) {
    if isStopped() {
        return (.stopped, false)
    }
    let fresh = performFreshCapture()
    let stopped = isStopped()
    if stopped && !fresh.captured { return (.stopped, false) }
    let disproved = freshOCRDisprovedPriorSnapshot(
        priorRecords: priorRecords, freshRecords: fresh.records, freshCaptureSucceeded: fresh.captured
    )
    if stopped {
        return (.stopped, disproved)
    }
    switch matchOCRTargetSafely(
        records: fresh.records,
        uid: nil,
        name: rawName,
        liveFrame: fresh.winFrame,
        allowSubstring: false
    ) {
    case .matched(let rec):
        let postId = readLiveIdentity()
        let vx = rec.x + rec.w / 2
        let vy = rec.y + rec.h / 2
        if let recheckErr = verifyLiveWindowBeforeDispatch(
            processAlive: postId.alive,
            capturedWindowID: fresh.capturedWindowID,
            liveWindowID: postId.windowID,
            expectedTitle: expectedTitle,
            liveTitle: postId.title,
            capturedFrame: fresh.winFrame,
            liveFrame: postId.frame,
            clickPoint: CGPoint(x: vx, y: vy)
        ) {
            return (.liveRecheckFailed(reason: recheckErr), disproved)
        }
        if isStopped() {
            return (.stopped, disproved)
        }
        return (.matched(rec, capturedWindowID: fresh.capturedWindowID, capturedFrame: fresh.winFrame), disproved)
    case .ambiguous(let query, let matches):
        return (.ambiguous(query: query, matches: matches), disproved)
    case .outOfBounds(let rec):
        return (.outOfBounds(rec), disproved)
    case .notFound:
        let cause: BlindSpotFailureCause
        if !fresh.captured {
            cause = .captureUnavailable
        } else if fresh.records.isEmpty {
            cause = .visionNoText
        } else {
            cause = .ocrTargetNotFound
        }
        return (.notFound(cause: cause, ocrCount: fresh.records.count), disproved)
    }
}

func matchOCRTargetSafely(
    records: [NodeRecord],
    uid: String?,
    name: String?,
    liveFrame: CGRect,
    allowSubstring: Bool = false
) -> OCRTargetMatch {
    func checkBounds(_ rec: NodeRecord) -> OCRTargetMatch {
        let vx = Double(rec.x + rec.w / 2)
        let vy = Double(rec.y + rec.h / 2)
        if liveFrame.width > 40 && liveFrame.height > 40 {
            let expanded = liveFrame.insetBy(dx: -2, dy: -2)
            if !expanded.contains(CGPoint(x: vx, y: vy)) {
                return .outOfBounds(rec)
            }
        }
        return .matched(rec)
    }

    if let u = uid, u.hasPrefix("@o") {
        let uidMatches = records.filter { $0.uid == u }
        guard uidMatches.count == 1 else {
            return uidMatches.count > 1 ? .ambiguous(query: u, matches: uidMatches) : .notFound
        }
        return checkBounds(uidMatches[0])
    }
    guard let rawName = name, !normalizeOCRLabel(rawName).isEmpty else {
        return .notFound
    }
    let cands = rawName
        .split(separator: "|")
        .map { normalizeOCRLabel(String($0)) }
        .filter { !$0.isEmpty }

    var exactMatches: [NodeRecord] = []
    var seenUids: Set<String> = []
    for cand in cands {
        for rec in records where normalizeOCRLabel(rec.label) == cand {
            if seenUids.insert(rec.uid).inserted {
                exactMatches.append(rec)
            }
        }
    }
    if exactMatches.count == 1 {
        return checkBounds(exactMatches[0])
    }
    if exactMatches.count > 1 {
        return .ambiguous(query: cands.joined(separator: "|"), matches: exactMatches)
    }

    guard allowSubstring else {
        return .notFound
    }
    for cand in cands {
        let sub = records.filter { normalizeOCRLabel($0.label).contains(cand) }
        if sub.count == 1 {
            return checkBounds(sub[0])
        }
        if sub.count > 1 {
            return .ambiguous(query: cand, matches: sub)
        }
    }
    return .notFound
}

func formatAXBlindNotice(
    reason: String,
    chromeNodeCount: Int,
    contentNodeCount: Int,
    screenRecordingPermitted: Bool? = nil,
    includeHint: Bool = true
) -> String {
    let perm: String
    if let p = screenRecordingPermitted {
        perm = p ? "permitted" : "denied"
    } else {
        perm = "not_checked"
    }
    let base = "# ax_blind reason=\"\(reason)\" content_els=\(contentNodeCount) chrome_els=\(chromeNodeCount) screen_recording=\(perm)"
    guard includeHint else {
        return base
    }
    let hint: String
    if screenRecordingPermitted == false {
        hint = "grant Screen Recording for app.ocr()/app.screenshot() (no prompt), or ask user for opt-in handoff (exposed host computer-use tool or manual Skydive)"
    } else {
        hint = "call app.ocr() or click(\"Exact Label\") for fresh exact-window OCR; ask user for opt-in handoff (exposed host computer-use tool or manual Skydive) if visual"
    }
    return "\(base) hint=\"\(hint)\""
}

func formatBlindSpotStepError(
    stepIndex: Int,
    op: String,
    requestedTarget: String,
    blindReason: String,
    chromeNodeCount: Int,
    cause: BlindSpotFailureCause,
    ocrCount: Int
) -> String {
    let handoff = "if visual/non-text control is needed, ask the user before optional handoff to a host-provided computer-use tool (only if exposed) or manual Skydive in the ChatGPT desktop app"
    switch cause {
    case .screenRecordingDenied:
        return "step \(stepIndex) (\(op)): target not found (\(requestedTarget)) - AX-blind window (\(blindReason), content_els=0, chrome_els=\(chromeNodeCount)) and Screen Recording denied (no prompt triggered); grant Screen Recording for scoped app.ocr()/app.screenshot(), or \(handoff) - no click/keystroke attempted"
    case .ocrDisabledByRequest:
        return "step \(stepIndex) (\(op)): target not found (\(requestedTarget)) - AX-blind window (\(blindReason), content_els=0, chrome_els=\(chromeNodeCount)) with ocr=false; call app.ocr() or omit ocr=false, or \(handoff) - no click/keystroke attempted"
    case .captureUnavailable:
        return "step \(stepIndex) (\(op)): target not found (\(requestedTarget)) - AX-blind window (\(blindReason), content_els=0, chrome_els=\(chromeNodeCount)) and exact target window capture unavailable (window missing/minimized/offscreen; no alternative window substituted); unminimize and call app.ocr(), or \(handoff) - no click/keystroke attempted"
    case .visionNoText:
        return "step \(stepIndex) (\(op)): target not found (\(requestedTarget)) - AX-blind window (\(blindReason), content_els=0, chrome_els=\(chromeNodeCount)) and Vision OCR found 0 text blocks (non-text/icon canvas); inspect with app.screenshot() or click(rx=,ry=), or \(handoff) - no click/keystroke attempted"
    case .ocrTargetNotFound:
        return "step \(stepIndex) (\(op)): target not found (\(requestedTarget)) - AX-blind window (\(blindReason), content_els=0, chrome_els=\(chromeNodeCount)); fresh exact-window Vision OCR found \(ocrCount) text blocks with no exact normalized match (substring matches refused); call app.ocr() / app.screenshot() to inspect or \(handoff) - no click/keystroke attempted"
    case .duplicateAttemptSuppressed:
        return "step \(stepIndex) (\(op)): target not found (\(requestedTarget)) - AX-blind recovery already failed on this unmutated window (duplicate capture suppressed); inspect with app.ocr() / app.screenshot() or \(handoff) - no click/keystroke attempted"
    }
}

func formatUnsupportedBlindSpotOpError(
    stepIndex: Int,
    op: String,
    requestedTarget: String,
    blindReason: String,
    chromeNodeCount: Int
) -> String {
    let handoff = "ask the user before optional handoff to a host-provided computer-use tool (only if exposed) or manual Skydive in the ChatGPT desktop app"
    return "step \(stepIndex) (\(op)): automatic AX-blind OCR recovery is limited to named click (refused auto-\(op) for \"\(requestedTarget)\" on \(blindReason), chrome_els=\(chromeNodeCount); no keystrokes or foreground HID); call app.ocr() / app.screenshot() or \(handoff) - no click/keystroke attempted"
}

func formatLiveRecheckError(stepIndex: Int, op: String, target: String, reason: String) -> String {
    return "step \(stepIndex) (\(op)): aborted before dispatch for \"\(target)\" because live window recheck failed (\(reason)); call app.ocr() to inspect - no click/keystroke attempted"
}

func formatAmbiguousOCRError(
    stepIndex: Int,
    op: String,
    query: String,
    matches: [NodeRecord],
    includeUid: Bool = true
) -> String {
    let preview = matches.prefix(4).map { rec in
        let cx = rec.x + rec.w / 2
        let cy = rec.y + rec.h / 2
        return includeUid ? "\(rec.uid) \"\(rec.label)\"@(\(cx),\(cy))" : "@(\(cx),\(cy))"
    }.joined(separator: ", ")
    let guidance = includeUid
        ? "target an explicit @oN UID or coordinates"
        : "call app.ocr() to inspect candidates and target an explicit @oN UID or coordinates"
    return "step \(stepIndex) (\(op)): ambiguous OCR target \"\(query)\" matched \(matches.count) blocks (\(preview)); \(guidance) - no click/keystroke attempted"
}

func formatStaleOCRTargetError(stepIndex: Int, op: String, uid: String, reason: String) -> String {
    return "step \(stepIndex) (\(op)): stale OCR target \(uid) (\(reason)); call app.ocr() to refresh @oN targets - no click/keystroke attempted"
}

func formatOutOfBoundsOCRError(stepIndex: Int, op: String, rec: NodeRecord) -> String {
    let cx = rec.x + rec.w / 2
    let cy = rec.y + rec.h / 2
    return "step \(stepIndex) (\(op)): OCR target \(rec.uid)@(\(cx),\(cy)) is outside the live window frame; call app.ocr() to refresh - no click/keystroke attempted"
}

func invokeMenuBar(_ pid: pid_t, path: [String]) -> Bool {
    let appEl = AXUIElementCreateApplication(pid)
    var ref: CFTypeRef?
    guard AXUIElementCopyAttributeValue(appEl, kAXMenuBarAttribute as CFString, &ref) == .success,
          let menuBar = ref else { return false }
    var current: AXUIElement = (menuBar as! AXUIElement)
    for (idx, segment) in path.enumerated() {
        let lower = segment.lowercased()
        let children = axChildren(current).flatMap { el -> [AXUIElement] in
            let r = axString(el, kAXRoleAttribute).lowercased()
            return (r == "axmenu" || r == "menu") ? axChildren(el) : [el]
        }
        guard let match = children.first(where: { axString($0, kAXTitleAttribute).lowercased() == lower })
            ?? children.first(where: { axString($0, kAXTitleAttribute).lowercased().contains(lower) }) else {
            return false
        }
        if idx == path.count - 1 {
            return AXUIElementPerformAction(match, kAXPressAction as CFString) == .success
        }
        let subChildren = axChildren(match)
        current = subChildren.first ?? match
    }
    return false
}

let userStoppedErrorMessage = "Error: [USER_STOPPED] User clicked Stop in the macOS menu bar. Do NOT retry or call fmu again; stop immediately and report to the user. (Click Resume on the fmu menu bar item or run 'fmu --resume' to re-enable.)"

let fmuPrefsPath: String = ProcessInfo.processInfo.environment["FMU_PREFS"]
    ?? (NSHomeDirectory() as NSString).appendingPathComponent(".fmu/prefs.json")

func loadFmuPrefs() -> [String: Any] {
    guard let data = FileManager.default.contents(atPath: fmuPrefsPath),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
    return obj
}

func saveFmuPrefs(_ updates: [String: Any]) {
    var prefs = loadFmuPrefs()
    for (k, v) in updates { prefs[k] = v }
    try? FileManager.default.createDirectory(atPath: (fmuPrefsPath as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    if let data = try? JSONSerialization.data(withJSONObject: prefs, options: [.prettyPrinted, .sortedKeys]) {
        try? data.write(to: URL(fileURLWithPath: fmuPrefsPath), options: .atomic)
    }
}

func sessionDisplayLabel(_ agent: String) -> String {
    let clean = cleanDisplayText(agent)
    return ["", "default", "Agent", "parallel"].contains(clean) ? "" : clean
}

func chromeGroupColor(_ name: String) -> NSColor {
    let hex: UInt32
    switch name {
    case "grey": hex = 0x5F6368
    case "blue": hex = 0x1A73E8
    case "red": hex = 0xD93025
    case "yellow": hex = 0xF9AB00
    case "green": hex = 0x188038
    case "pink": hex = 0xD01884
    case "purple": hex = 0xA142F4
    case "cyan": hex = 0x007B83
    case "orange": hex = 0xFA903E
    default: hex = 0x5F6368
    }
    return NSColor(
        calibratedRed: CGFloat((hex >> 16) & 0xFF) / 255.0,
        green: CGFloat((hex >> 8) & 0xFF) / 255.0,
        blue: CGFloat(hex & 0xFF) / 255.0,
        alpha: 1.0
    )
}

enum FMUIcon {
    case play, stop, target, monitor, expand, compact, dock, reset, close, closeTabs, shield

    func draw(in r: NSRect, color: NSColor) {
        let w = r.width
        let h = r.height
        func pt(_ x: CGFloat, _ y: CGFloat) -> NSPoint { NSPoint(x: r.minX + x * w, y: r.minY + y * h) }
        let path = NSBezierPath()
        path.lineWidth = max(1.2, w * 0.11)
        path.lineCapStyle = .round
        path.lineJoinStyle = .round
        func arrowHead(tip: NSPoint, from tail: NSPoint) {
            let dir = atan2(tip.y - tail.y, tip.x - tail.x)
            let len = w * 0.26
            for spread in [-0.62, 0.62] {
                let a = dir + .pi + spread
                path.move(to: NSPoint(x: tip.x + cos(a) * len, y: tip.y + sin(a) * len))
                path.line(to: tip)
            }
        }
        color.setStroke()
        color.setFill()
        switch self {
        case .play:
            path.move(to: pt(0.26, 0.16))
            path.line(to: pt(0.86, 0.5))
            path.line(to: pt(0.26, 0.84))
            path.close()
            path.fill()
        case .stop:
            NSBezierPath(roundedRect: NSRect(x: r.minX + w * 0.2, y: r.minY + h * 0.2, width: w * 0.6, height: h * 0.6), xRadius: w * 0.1, yRadius: h * 0.1).fill()
        case .target:
            path.appendOval(in: r.insetBy(dx: w * 0.2, dy: h * 0.2))
            for (a, b) in [((0.5, 0.0), (0.5, 0.24)), ((0.5, 0.76), (0.5, 1.0)), ((0.0, 0.5), (0.24, 0.5)), ((0.76, 0.5), (1.0, 0.5))] {
                path.move(to: pt(a.0, a.1))
                path.line(to: pt(b.0, b.1))
            }
            path.stroke()
            NSBezierPath(ovalIn: NSRect(x: r.midX - w * 0.09, y: r.midY - h * 0.09, width: w * 0.18, height: h * 0.18)).fill()
        case .monitor:
            path.appendRoundedRect(NSRect(x: r.minX + w * 0.06, y: r.minY + h * 0.3, width: w * 0.88, height: h * 0.58), xRadius: w * 0.08, yRadius: h * 0.08)
            path.move(to: pt(0.5, 0.3))
            path.line(to: pt(0.5, 0.13))
            path.move(to: pt(0.3, 0.12))
            path.line(to: pt(0.7, 0.12))
            path.stroke()
        case .expand, .compact:
            let pairs: [(NSPoint, NSPoint)] = self == .expand
                ? [(pt(0.58, 0.58), pt(0.88, 0.88)), (pt(0.42, 0.42), pt(0.12, 0.12))]
                : [(pt(0.88, 0.88), pt(0.6, 0.6)), (pt(0.12, 0.12), pt(0.4, 0.4))]
            for (tail, tip) in pairs {
                path.move(to: tail)
                path.line(to: tip)
                arrowHead(tip: tip, from: tail)
            }
            path.stroke()
        case .dock:
            path.appendRoundedRect(r.insetBy(dx: w * 0.08, dy: h * 0.16), xRadius: w * 0.08, yRadius: h * 0.08)
            path.stroke()
            NSBezierPath(roundedRect: NSRect(x: r.minX + w * 0.54, y: r.minY + h * 0.5, width: w * 0.26, height: h * 0.22), xRadius: w * 0.04, yRadius: h * 0.04).fill()
        case .reset:
            let c = NSPoint(x: r.midX, y: r.midY)
            let radius = w * 0.32
            path.appendArc(withCenter: c, radius: radius, startAngle: 135, endAngle: 405, clockwise: false)
            path.stroke()
            let endAngle = 45.0 * Double.pi / 180.0
            let p = NSPoint(x: c.x + radius * cos(endAngle), y: c.y + radius * sin(endAngle))
            let dir = NSPoint(x: cos(endAngle + Double.pi / 2), y: sin(endAngle + Double.pi / 2))
            let nrm = NSPoint(x: cos(endAngle), y: sin(endAngle))
            let len = w * 0.34
            let head = NSBezierPath()
            head.move(to: NSPoint(x: p.x + dir.x * len * 0.55, y: p.y + dir.y * len * 0.55))
            head.line(to: NSPoint(x: p.x + nrm.x * len * 0.5 - dir.x * len * 0.25, y: p.y + nrm.y * len * 0.5 - dir.y * len * 0.25))
            head.line(to: NSPoint(x: p.x - nrm.x * len * 0.5 - dir.x * len * 0.25, y: p.y - nrm.y * len * 0.5 - dir.y * len * 0.25))
            head.close()
            head.fill()
        case .close:
            path.move(to: pt(0.24, 0.24))
            path.line(to: pt(0.76, 0.76))
            path.move(to: pt(0.24, 0.76))
            path.line(to: pt(0.76, 0.24))
            path.stroke()
        case .closeTabs:
            path.move(to: pt(0.02, 0.16))
            path.line(to: pt(0.98, 0.16))
            path.move(to: pt(0.12, 0.16))
            path.line(to: pt(0.2, 0.82))
            path.line(to: pt(0.8, 0.82))
            path.line(to: pt(0.88, 0.16))
            path.move(to: pt(0.4, 0.36))
            path.line(to: pt(0.6, 0.6))
            path.move(to: pt(0.4, 0.6))
            path.line(to: pt(0.6, 0.36))
            path.stroke()
        case .shield:
            path.move(to: pt(0.5, 0.9))
            path.line(to: pt(0.84, 0.74))
            path.line(to: pt(0.84, 0.44))
            path.curve(to: pt(0.5, 0.1), controlPoint1: pt(0.84, 0.26), controlPoint2: pt(0.68, 0.15))
            path.curve(to: pt(0.16, 0.44), controlPoint1: pt(0.32, 0.15), controlPoint2: pt(0.16, 0.26))
            path.line(to: pt(0.16, 0.74))
            path.close()
            path.move(to: pt(0.35, 0.48))
            path.line(to: pt(0.46, 0.37))
            path.line(to: pt(0.66, 0.59))
            path.stroke()
        }
    }

    func menuImage(size: CGFloat = 14) -> NSImage {
        let img = NSImage(size: NSSize(width: size, height: size), flipped: false) { rect in
            self.draw(in: rect.insetBy(dx: 0.5, dy: 0.5), color: .black)
            return true
        }
        img.isTemplate = true
        return img
    }

    static func statusDotImage(_ color: NSColor, size: CGFloat = 14) -> NSImage {
        let img = NSImage(size: NSSize(width: size, height: size), flipped: false) { rect in
            color.setFill()
            NSBezierPath(ovalIn: rect.insetBy(dx: size * 0.28, dy: size * 0.28)).fill()
            return true
        }
        img.isTemplate = false
        return img
    }
}

func drawIconLabel(_ icon: FMUIcon?, _ label: NSAttributedString, centeredIn rect: NSRect, iconSize: CGFloat, color: NSColor) {
    let sz = label.size()
    let gap: CGFloat = (icon != nil && label.length > 0) ? 4 : 0
    let iconW: CGFloat = icon == nil ? 0 : iconSize
    var x = rect.midX - (iconW + gap + sz.width) / 2
    if let icon = icon {
        icon.draw(in: NSRect(x: x, y: rect.midY - iconSize / 2, width: iconSize, height: iconSize), color: color)
        x += iconW + gap
    }
    label.draw(at: NSPoint(x: x, y: rect.midY - sz.height / 2))
}

final class FMUHudPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

func cleanDisplayText(_ raw: String) -> String {
    let invisible: Set<Unicode.Scalar> = [
        "\u{200E}", "\u{200F}", "\u{202A}", "\u{202B}", "\u{202C}", "\u{202D}", "\u{202E}",
        "\u{2066}", "\u{2067}", "\u{2068}", "\u{2069}", "\u{FEFF}"
    ]
    var scalars = String.UnicodeScalarView()
    for sc in raw.unicodeScalars where !invisible.contains(sc) {
        scalars.append(sc)
    }
    return String(scalars).trimmingCharacters(in: .whitespacesAndNewlines)
}

final class FMUHighlightView: NSView {
    var targetLabel: String = ""
    var opLabel: String = ""
    var cursorLocalPt: CGPoint?
    var cursorLabel: String = ""
    var pulsePhase: Int = 0

    override var isFlipped: Bool { true }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.saveGState()
        defer { ctx.restoreGState() }

        let pulseAlpha: CGFloat = (pulsePhase % 2 == 0) ? 0.96 : 0.74
        let outerInset = bounds.insetBy(dx: 2.0, dy: 2.0)
        let glowRect = bounds.insetBy(dx: 4.5, dy: 4.5)

        // Subtle outer emerald glow
        let glowPath = NSBezierPath(roundedRect: outerInset, xRadius: 12, yRadius: 12)
        glowPath.lineWidth = 6.0
        NSColor(calibratedRed: 0.12, green: 0.88, blue: 0.40, alpha: 0.30 * pulseAlpha).setStroke()
        glowPath.stroke()

        // Crisp neon green border around the target window
        let borderPath = NSBezierPath(roundedRect: glowRect, xRadius: 10, yRadius: 10)
        borderPath.lineWidth = 2.8
        NSColor(calibratedRed: 0.20, green: 0.95, blue: 0.45, alpha: pulseAlpha).setStroke()
        borderPath.stroke()

        // High-contrast viewfinder corner brackets
        let bLen: CGFloat = min(22.0, min(glowRect.width, glowRect.height) * 0.16)
        let corners = NSBezierPath()
        // Top-left
        corners.move(to: NSPoint(x: glowRect.minX, y: glowRect.minY + bLen))
        corners.line(to: NSPoint(x: glowRect.minX, y: glowRect.minY))
        corners.line(to: NSPoint(x: glowRect.minX + bLen, y: glowRect.minY))
        // Top-right
        corners.move(to: NSPoint(x: glowRect.maxX - bLen, y: glowRect.minY))
        corners.line(to: NSPoint(x: glowRect.maxX, y: glowRect.minY))
        corners.line(to: NSPoint(x: glowRect.maxX, y: glowRect.minY + bLen))
        // Bottom-left
        corners.move(to: NSPoint(x: glowRect.minX, y: glowRect.maxY - bLen))
        corners.line(to: NSPoint(x: glowRect.minX, y: glowRect.maxY))
        corners.line(to: NSPoint(x: glowRect.minX + bLen, y: glowRect.maxY))
        // Bottom-right
        corners.move(to: NSPoint(x: glowRect.maxX - bLen, y: glowRect.maxY))
        corners.line(to: NSPoint(x: glowRect.maxX, y: glowRect.maxY))
        corners.line(to: NSPoint(x: glowRect.maxX, y: glowRect.maxY - bLen))
        corners.lineWidth = 4.2
        corners.lineCapStyle = .round
        corners.lineJoinStyle = .round
        NSColor(calibratedRed: 0.40, green: 1.0, blue: 0.62, alpha: 1.0).setStroke()
        corners.stroke()

        // Top floating banner pill showing which window fmu is controlling (auto-truncating on narrow windows)
        let cleanTarget = cleanDisplayText(targetLabel.isEmpty ? "Target Window" : targetLabel)
        let cleanOp = cleanDisplayText(opLabel)
        let badgeText = bounds.width < 290
            ? "fmu: \(cleanTarget)\(cleanOp.isEmpty ? "" : " · \(cleanOp)")"
            : "fmu Working Here: \(cleanTarget)\(cleanOp.isEmpty ? "" : " · \(cleanOp)")"
        let pStyle = NSMutableParagraphStyle()
        pStyle.lineBreakMode = .byTruncatingTail
        pStyle.alignment = .center
        let badgeAttrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 11.5, weight: .bold),
            .foregroundColor: NSColor.white,
            .paragraphStyle: pStyle
        ]
        let badgeStr = NSAttributedString(string: badgeText, attributes: badgeAttrs)
        let badgeSz = badgeStr.size()
        let badgeW = min(max(80, bounds.width - 20), ceil(badgeSz.width) + 38)
        let badgeH: CGFloat = 24
        let badgeRect = NSRect(x: max(10, (bounds.width - badgeW) / 2.0), y: 8, width: badgeW, height: badgeH)
        let badgeBg = NSBezierPath(roundedRect: badgeRect, xRadius: 7, yRadius: 7)
        NSColor(calibratedRed: 0.06, green: 0.36, blue: 0.17, alpha: 0.96).setFill()
        badgeBg.fill()
        badgeBg.lineWidth = 1.3
        NSColor(calibratedRed: 0.28, green: 0.98, blue: 0.50, alpha: 0.96).setStroke()
        badgeBg.stroke()
        FMUIcon.target.draw(in: NSRect(x: badgeRect.minX + 10, y: badgeRect.midY - 6, width: 12, height: 12), color: .white)
        let textDrawRect = NSRect(
            x: badgeRect.minX + 26,
            y: badgeRect.minY + (badgeH - badgeSz.height) / 2.0,
            width: badgeRect.width - 36,
            height: ceil(badgeSz.height) + 2
        )
        badgeStr.draw(in: textDrawRect)

        // Target reticle + action label at virtual cursor position inside the window
        if let pt = cursorLocalPt, pt.x >= 0, pt.y >= 0, pt.x <= bounds.width, pt.y <= bounds.height {
            let ringRadius: CGFloat = 13.0 + CGFloat(pulsePhase % 3) * 4.0
            let ring = NSBezierPath(ovalIn: NSRect(x: pt.x - ringRadius, y: pt.y - ringRadius, width: ringRadius * 2, height: ringRadius * 2))
            ring.lineWidth = 2.2
            NSColor(calibratedRed: 0.20, green: 0.96, blue: 0.46, alpha: 0.88).setStroke()
            ring.stroke()

            let dot = NSBezierPath(ovalIn: NSRect(x: pt.x - 5, y: pt.y - 5, width: 10, height: 10))
            NSColor(calibratedRed: 0.20, green: 0.96, blue: 0.46, alpha: 1.0).setFill()
            dot.fill()
            NSColor.white.setStroke()
            dot.lineWidth = 1.4
            dot.stroke()

            let cleanCurLbl = cleanDisplayText(cursorLabel)
            let tagText = cleanCurLbl.isEmpty ? cleanOp : (cleanOp.isEmpty ? cleanCurLbl : "\(cleanOp): \(cleanCurLbl)")
            if !tagText.isEmpty {
                let tagP = NSMutableParagraphStyle()
                tagP.lineBreakMode = .byTruncatingTail
                let tagAttrs: [NSAttributedString.Key: Any] = [
                    .font: NSFont.systemFont(ofSize: 10.5, weight: .bold),
                    .foregroundColor: NSColor.white,
                    .paragraphStyle: tagP
                ]
                let tagStr = NSAttributedString(string: tagText, attributes: tagAttrs)
                let tagSz = tagStr.size()
                let tagW = min(max(60, bounds.width - 24), ceil(tagSz.width) + 14)
                let tagH: CGFloat = 19
                let offset = ringRadius + 4.0
                let tx: CGFloat
                let ty: CGFloat
                if pt.x + offset + tagW <= bounds.width - 10 {
                    tx = pt.x + offset
                    ty = min(bounds.height - tagH - 10, max(36, pt.y - tagH / 2))
                } else if pt.x - offset - tagW >= 10 {
                    tx = pt.x - offset - tagW
                    ty = min(bounds.height - tagH - 10, max(36, pt.y - tagH / 2))
                } else {
                    tx = min(bounds.width - tagW - 10, max(10, pt.x - tagW / 2))
                    ty = max(36, pt.y - offset - tagH)
                }
                let tagRect = NSRect(x: tx, y: ty, width: tagW, height: tagH)
                let tagBg = NSBezierPath(roundedRect: tagRect, xRadius: 5, yRadius: 5)
                NSColor(calibratedRed: 0.06, green: 0.38, blue: 0.18, alpha: 0.95).setFill()
                tagBg.fill()
                tagBg.lineWidth = 1.0
                NSColor(calibratedRed: 0.30, green: 0.98, blue: 0.52, alpha: 0.9).setStroke()
                tagBg.stroke()
                tagStr.draw(in: NSRect(x: tagRect.minX + 7, y: tagRect.minY + (tagH - tagSz.height) / 2.0, width: tagW - 14, height: ceil(tagSz.height) + 2))
            }
        }
    }
}

final class FMUHudView: NSView {
    var state: String = "idle"
    var isLiveInFlight: Bool = false
    var elapsedSec: Double = 0.0
    var stepCount: Int = 0
    var surface: String = "idle"
    var target: String = ""
    var op: String = ""
    var spinnerPhase: Int = 0
    var justResumed: Bool = false
    var showPreview: Bool = false
    var isZoomedPreview: Bool = false
    var highlightActive: Bool = false
    var isHeadlessWeb: Bool = false
    var previewImage: CGImage?
    var coordRect: CGRect = CGRect(x: 0, y: 0, width: 1280, height: 800)
    var cursorPt: CGPoint?
    var cursorLabel: String = ""
    var agentLabel: String = ""
    var isHovered: Bool = false
    var isStopHovered: Bool = false
    var isCloseHovered: Bool = false
    var isHighlightHovered: Bool = false
    var isTogglePreviewHovered: Bool = false
    var isZoomHovered: Bool = false
    var isPreviewHovered: Bool = false
    fileprivate var closeRect: NSRect = .zero
    fileprivate var highlightBtnRect: NSRect = .zero
    fileprivate var togglePreviewBtnRect: NSRect = .zero
    fileprivate var zoomBtnRect: NSRect = .zero
    fileprivate var stopBtnRect: NSRect = .zero
    fileprivate var previewStageRect: NSRect = .zero
    private var trackingArea: NSTrackingArea?
    private var dragStartMouseScreen: NSPoint?
    private var dragStartWinOrigin: NSPoint?
    private var didDragHud: Bool = false

    override var isFlipped: Bool { false }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        return true
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let existing = trackingArea {
            removeTrackingArea(existing)
        }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        trackingArea = area
    }

    override func resetCursorRects() {
        super.resetCursorRects()
        addCursorRect(bounds, cursor: .pointingHand)
    }

    override func mouseEntered(with event: NSEvent) {
        isHovered = true
        NSCursor.pointingHand.set()
        needsDisplay = true
    }

    override func mouseMoved(with event: NSEvent) {
        let pt = convert(event.locationInWindow, from: nil)
        let overClose = closeRect.width > 0 && closeRect.insetBy(dx: -4, dy: -4).contains(pt)
        let overStop = (state == "working") && stopBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overHl = (state == "working") && highlightBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overToggle = (state == "working") && togglePreviewBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overZoom = (state == "working" && showPreview) && zoomBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overPrev = (state == "working" && showPreview) && previewStageRect.contains(pt)
        if overClose != isCloseHovered || overStop != isStopHovered || overHl != isHighlightHovered || overToggle != isTogglePreviewHovered || overZoom != isZoomHovered || overPrev != isPreviewHovered || !isHovered {
            isHovered = true
            isCloseHovered = overClose
            isStopHovered = overStop
            isHighlightHovered = overHl
            isTogglePreviewHovered = overToggle
            isZoomHovered = overZoom
            isPreviewHovered = overPrev
            needsDisplay = true
        }
    }

    override func mouseExited(with event: NSEvent) {
        isHovered = false
        isStopHovered = false
        isCloseHovered = false
        isHighlightHovered = false
        isTogglePreviewHovered = false
        isZoomHovered = false
        isPreviewHovered = false
        NSCursor.arrow.set()
        needsDisplay = true
    }

    override func mouseDown(with event: NSEvent) {
        didDragHud = false
        dragStartMouseScreen = NSEvent.mouseLocation
        dragStartWinOrigin = window?.frame.origin
    }

    override func mouseDragged(with event: NSEvent) {
        guard let startMouse = dragStartMouseScreen,
              let startOrigin = dragStartWinOrigin,
              let win = window else { return }
        let cur = NSEvent.mouseLocation
        let dx = cur.x - startMouse.x
        let dy = cur.y - startMouse.y
        if !didDragHud && hypot(dx, dy) < 4.0 {
            return
        }
        didDragHud = true
        let newOrigin = NSPoint(x: startOrigin.x + dx, y: startOrigin.y + dy)
        win.setFrameOrigin(newOrigin)
        MenuBarController.shared.setCustomHudOrigin(newOrigin)
    }

    override func mouseUp(with event: NSEvent) {
        let wasDrag = didDragHud
        dragStartMouseScreen = nil
        dragStartWinOrigin = nil
        didDragHud = false
        if wasDrag { return }

        let pt = convert(event.locationInWindow, from: nil)
        if closeRect.width > 0 && closeRect.insetBy(dx: -4, dy: -4).contains(pt) {
            if state == "stopped" {
                MenuBarController.shared.dismissStoppedHud()
            } else {
                MenuBarController.shared.dismissHoldingHud()
            }
            return
        }
        if state == "working" {
            if stopBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
                MenuBarController.shared.performPrimaryClick()
                return
            }
            if togglePreviewBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
                MenuBarController.shared.toggleLivePreview()
                return
            }
            if showPreview && zoomBtnRect.width > 0 && zoomBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
                MenuBarController.shared.toggleZoomPreview()
                return
            }
            if highlightBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
                MenuBarController.shared.triggerHighlightWindow()
                return
            }
            if showPreview && previewStageRect.contains(pt) {
                if event.clickCount >= 2 {
                    MenuBarController.shared.toggleZoomPreview()
                } else {
                    MenuBarController.shared.triggerHighlightWindow()
                }
                return
            }
            MenuBarController.shared.triggerHighlightWindow()
            return
        }
        if state == "stopped" {
            MenuBarController.shared.performPrimaryClick()
        }
    }

    override func rightMouseUp(with event: NSEvent) {
        MenuBarController.shared.showContextMenuFromHud(event: event, in: self)
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.saveGState()
        defer { ctx.restoreGState() }

        let boundsRect = bounds.insetBy(dx: 1.0, dy: 1.0)
        let bgPath = NSBezierPath(roundedRect: boundsRect, xRadius: 12, yRadius: 12)

        // Deep charcoal glass background
        let bgWhite: CGFloat = (isHovered && state == "stopped") ? 0.13 : 0.09
        NSColor(calibratedRed: bgWhite, green: bgWhite + 0.01, blue: bgWhite + 0.03, alpha: 0.97).setFill()
        bgPath.fill()

        // High-contrast status border
        bgPath.lineWidth = highlightActive ? 2.0 : (isHovered ? 1.8 : 1.5)
        if state == "stopped" {
            NSColor(calibratedRed: 1.0, green: 0.27, blue: 0.23, alpha: 0.95).setStroke()
        } else if state == "working" {
            let borderAlpha: CGFloat = highlightActive ? 1.0 : 0.92
            NSColor(calibratedRed: 0.20, green: 0.88, blue: 0.40, alpha: borderAlpha).setStroke()
        } else {
            NSColor(calibratedWhite: 0.45, alpha: 0.65).setStroke()
        }
        bgPath.stroke()

        // Top header bar is always 44pt tall at the top of the HUD card
        let headerMidY = bounds.maxY - 22.0
        let iconCenter = CGPoint(x: 21, y: headerMidY)

        if state == "stopped" {
            let circle = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 8, y: iconCenter.y - 8, width: 16, height: 16))
            NSColor(calibratedRed: 1.0, green: 0.23, blue: 0.19, alpha: 1.0).setFill()
            circle.fill()
            let sq = NSBezierPath(roundedRect: NSRect(x: iconCenter.x - 3.5, y: iconCenter.y - 3.5, width: 7, height: 7), xRadius: 1.2, yRadius: 1.2)
            NSColor.white.setFill()
            sq.fill()
        } else if state == "working" {
            let track = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 8, y: iconCenter.y - 8, width: 16, height: 16))
            track.lineWidth = 2.0
            NSColor(calibratedRed: 0.19, green: 0.82, blue: 0.35, alpha: 0.25).setStroke()
            track.stroke()

            let startDeg = CGFloat((spinnerPhase * 45) % 360)
            let endDeg = startDeg + 230.0
            let arc = NSBezierPath()
            arc.appendArc(withCenter: iconCenter, radius: 8.0, startAngle: startDeg, endAngle: endDeg, clockwise: false)
            arc.lineWidth = 2.2
            arc.lineCapStyle = .round
            NSColor(calibratedRed: 0.22, green: 0.92, blue: 0.42, alpha: 1.0).setStroke()
            arc.stroke()

            let dot = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 3.5, y: iconCenter.y - 3.5, width: 7, height: 7))
            NSColor(calibratedRed: 0.22, green: 0.92, blue: 0.42, alpha: 1.0).setFill()
            dot.fill()
        } else {
            let circle = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 7, y: iconCenter.y - 7, width: 14, height: 14))
            NSColor(calibratedRed: 0.19, green: 0.82, blue: 0.35, alpha: 0.9).setFill()
            circle.fill()
        }

        // Right CTA Pill Buttons in Header
        closeRect = .zero
        highlightBtnRect = .zero
        togglePreviewBtnRect = .zero
        zoomBtnRect = .zero
        stopBtnRect = .zero
        previewStageRect = .zero

        var rightEdge = bounds.maxX - 9
        var leftOfButtons = rightEdge
        let btnH: CGFloat = 25

        if state == "stopped" || (state == "working" && !isLiveInFlight) {
            let xRect = NSRect(x: rightEdge - 20, y: headerMidY - 10, width: 20, height: 20)
            closeRect = xRect
            if isCloseHovered {
                let xBg = NSBezierPath(ovalIn: xRect)
                NSColor(calibratedWhite: 1.0, alpha: 0.18).setFill()
                xBg.fill()
            }
            FMUIcon.close.draw(
                in: NSRect(x: xRect.midX - 5, y: xRect.midY - 5, width: 10, height: 10),
                color: NSColor(calibratedWhite: isCloseHovered ? 1.0 : 0.72, alpha: 0.95)
            )
            rightEdge = xRect.minX - 6
            leftOfButtons = rightEdge
        }

        if state == "stopped" || state == "working" {
            let btnText: String
            let btnIcon: FMUIcon
            let btnColor: NSColor
            if state == "stopped" {
                btnText = "Click to Resume"
                btnIcon = .play
                btnColor = (isHovered && !isCloseHovered)
                    ? NSColor(calibratedRed: 0.20, green: 0.78, blue: 0.35, alpha: 1.0)
                    : NSColor(calibratedRed: 0.16, green: 0.68, blue: 0.29, alpha: 1.0)
            } else {
                btnText = "Stop"
                btnIcon = .stop
                btnColor = isStopHovered
                    ? NSColor(calibratedRed: 1.0, green: 0.28, blue: 0.24, alpha: 1.0)
                    : NSColor(calibratedRed: 0.92, green: 0.20, blue: 0.18, alpha: 1.0)
            }

            let btnFont = NSFont.systemFont(ofSize: 11.0, weight: .bold)
            let btnAttrs: [NSAttributedString.Key: Any] = [
                .font: btnFont,
                .foregroundColor: NSColor.white
            ]
            let btnAttrStr = NSAttributedString(string: btnText, attributes: btnAttrs)
            let btnTextSz = btnAttrStr.size()
            let btnW = ceil(btnTextSz.width) + 29
            let btnRect = NSRect(x: rightEdge - btnW, y: headerMidY - btnH / 2, width: btnW, height: btnH)
            stopBtnRect = btnRect
            let btnPath = NSBezierPath(roundedRect: btnRect, xRadius: 6.5, yRadius: 6.5)
            btnColor.setFill()
            btnPath.fill()
            if isStopHovered {
                btnPath.lineWidth = 1.2
                NSColor(calibratedWhite: 1.0, alpha: 0.5).setStroke()
                btnPath.stroke()
            }
            drawIconLabel(btnIcon, btnAttrStr, centeredIn: btnRect, iconSize: 9, color: .white)
            leftOfButtons = btnRect.minX - 5
        }

        // Secondary Highlight + Zoom + Preview Toggle buttons when working
        if state == "working" {
            // 1. Compact preview expand/collapse toggle button (vector chevron)
            let togW: CGFloat = 24
            let togRect = NSRect(x: leftOfButtons - togW, y: headerMidY - btnH / 2, width: togW, height: btnH)
            togglePreviewBtnRect = togRect
            let togPath = NSBezierPath(roundedRect: togRect, xRadius: 6, yRadius: 6)
            NSColor(calibratedWhite: isTogglePreviewHovered ? 0.32 : 0.20, alpha: 0.88).setFill()
            togPath.fill()
            togPath.lineWidth = 1.0
            NSColor(calibratedWhite: isTogglePreviewHovered ? 0.65 : 0.38, alpha: 0.85).setStroke()
            togPath.stroke()

            let chev = NSBezierPath()
            let cx = togRect.midX
            let cy = togRect.midY
            if showPreview {
                chev.move(to: NSPoint(x: cx - 4.2, y: cy - 1.8))
                chev.line(to: NSPoint(x: cx, y: cy + 2.4))
                chev.line(to: NSPoint(x: cx + 4.2, y: cy - 1.8))
            } else {
                chev.move(to: NSPoint(x: cx - 4.2, y: cy + 1.8))
                chev.line(to: NSPoint(x: cx, y: cy - 2.4))
                chev.line(to: NSPoint(x: cx + 4.2, y: cy + 1.8))
            }
            chev.lineWidth = 1.8
            chev.lineCapStyle = .round
            chev.lineJoinStyle = .round
            NSColor(calibratedWhite: 0.94, alpha: 1.0).setStroke()
            chev.stroke()
            leftOfButtons = togRect.minX - 5

            // 2. HD Large Monitor Zoom toggle when preview is expanded
            if showPreview {
                let zmW: CGFloat = 24
                let zmRect = NSRect(x: leftOfButtons - zmW, y: headerMidY - btnH / 2, width: zmW, height: btnH)
                zoomBtnRect = zmRect
                let zmPath = NSBezierPath(roundedRect: zmRect, xRadius: 6, yRadius: 6)
                let zmFillWhite: CGFloat = isZoomedPreview ? 0.28 : (isZoomHovered ? 0.32 : 0.20)
                NSColor(calibratedWhite: zmFillWhite, alpha: 0.90).setFill()
                zmPath.fill()
                zmPath.lineWidth = isZoomedPreview ? 1.2 : 1.0
                if isZoomedPreview {
                    NSColor(calibratedRed: 0.28, green: 0.92, blue: 0.48, alpha: 0.85).setStroke()
                } else {
                    NSColor(calibratedWhite: isZoomHovered ? 0.65 : 0.38, alpha: 0.85).setStroke()
                }
                zmPath.stroke()

                (isZoomedPreview ? FMUIcon.compact : FMUIcon.expand).draw(
                    in: NSRect(x: zmRect.midX - 6, y: zmRect.midY - 6, width: 12, height: 12),
                    color: .white
                )
                leftOfButtons = zmRect.minX - 5
            }

            // 3. Highlight button
            let hlText = highlightActive ? "Active" : "Highlight"
            let hlAttrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 10.5, weight: .semibold),
                .foregroundColor: NSColor.white
            ]
            let hlStr = NSAttributedString(string: hlText, attributes: hlAttrs)
            let hlSz = hlStr.size()
            let hlW = ceil(hlSz.width) + 26
            let hlRect = NSRect(x: leftOfButtons - hlW, y: headerMidY - btnH / 2, width: hlW, height: btnH)
            highlightBtnRect = hlRect
            let hlPath = NSBezierPath(roundedRect: hlRect, xRadius: 6, yRadius: 6)
            let hlAlpha: CGFloat = highlightActive ? 0.48 : (isHighlightHovered ? 0.36 : 0.22)
            NSColor(calibratedRed: 0.16, green: 0.78, blue: 0.38, alpha: hlAlpha).setFill()
            hlPath.fill()
            hlPath.lineWidth = highlightActive ? 1.4 : 1.0
            NSColor(calibratedRed: 0.25, green: 0.95, blue: 0.48, alpha: highlightActive ? 0.98 : 0.75).setStroke()
            hlPath.stroke()
            drawIconLabel(.target, hlStr, centeredIn: hlRect, iconSize: 10, color: .white)
            leftOfButtons = hlRect.minX - 6
        }

        // Center 2-line title & subtitle in Header
        let textLeft: CGFloat = 36
        let maxTextW = max(70, leftOfButtons - textLeft)

        let titleStr: String
        let subStr: String
        if state == "stopped" {
            titleStr = "fmu Agent Stopped"
            subStr = "All agent actions blocked"
        } else if state == "working" {
            if isLiveInFlight && elapsedSec >= 0.15 {
                titleStr = String(format: "fmu Working (%.1fs)", elapsedSec)
            } else if isLiveInFlight {
                titleStr = "fmu Working · Live"
            } else {
                titleStr = stepCount > 1 ? "fmu Live View · \(stepCount) steps" : "fmu Live View"
            }
            let surfLabel = (surface == "web" || surface == "browser") ? "Web" : "App"
            let tgt = cleanDisplayText(target.isEmpty ? (surfLabel == "Web" ? "Browser" : "macOS") : target)
            let opLabel = cleanDisplayText(op.isEmpty ? "work" : op)
            let who = sessionDisplayLabel(agentLabel)
            subStr = who.isEmpty ? "\(surfLabel): \(tgt) → \(opLabel)" : "\(who) · \(surfLabel): \(tgt) → \(opLabel)"
        } else {
            titleStr = "fmu Agent Resumed"
            subStr = "Ready (Idle)"
        }

        let pStyle = NSMutableParagraphStyle()
        pStyle.lineBreakMode = .byTruncatingTail

        let titleAttrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 11.5, weight: .bold),
            .foregroundColor: NSColor.white,
            .paragraphStyle: pStyle
        ]
        let subAttrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.monospacedDigitSystemFont(ofSize: 10.0, weight: .medium),
            .foregroundColor: NSColor(calibratedWhite: 0.78, alpha: 0.95),
            .paragraphStyle: pStyle
        ]

        NSAttributedString(string: titleStr, attributes: titleAttrs).draw(
            in: NSRect(x: textLeft, y: headerMidY + 1, width: maxTextW, height: 15)
        )
        NSAttributedString(string: subStr, attributes: subAttrs).draw(
            in: NSRect(x: textLeft, y: headerMidY - 14, width: maxTextW, height: 14)
        )

        // Real-Time Pixel Live Screen Stage below Header when Working
        if state == "working" && showPreview && bounds.height > 80 {
            let stage = NSRect(x: 8, y: 8, width: bounds.width - 16, height: bounds.height - 50)
            previewStageRect = stage
            let stagePath = NSBezierPath(roundedRect: stage, xRadius: 8, yRadius: 8)
            NSColor(calibratedRed: 0.04, green: 0.05, blue: 0.07, alpha: 0.99).setFill()
            stagePath.fill()
            stagePath.lineWidth = (highlightActive || isPreviewHovered) ? 1.4 : 1.0
            if highlightActive {
                NSColor(calibratedRed: 0.25, green: 0.96, blue: 0.48, alpha: 0.95).setStroke()
            } else {
                NSColor(calibratedWhite: isPreviewHovered ? 0.55 : 0.25, alpha: 0.85).setStroke()
            }
            stagePath.stroke()

            let captionH: CGFloat = 18
            let viewport = NSRect(
                x: stage.minX + 6,
                y: stage.minY + captionH + 4,
                width: stage.width - 12,
                height: stage.height - captionH - 10
            )

            // Aspect-fit using actual CGImage dimensions when available so pixel proportions are 100% exact
            let imgAspectW: CGFloat
            let imgAspectH: CGFloat
            if let cgImg = previewImage, cgImg.width > 0, cgImg.height > 0 {
                imgAspectW = CGFloat(cgImg.width)
                imgAspectH = CGFloat(cgImg.height)
            } else {
                imgAspectW = max(120.0, coordRect.width)
                imgAspectH = max(90.0, coordRect.height)
            }
            let scale = min(viewport.width / imgAspectW, viewport.height / imgAspectH)
            let drawW = max(80.0, floor(imgAspectW * scale))
            let drawH = max(54.0, floor(imgAspectH * scale))
            let winDrawRect = NSRect(
                x: floor(viewport.midX - drawW / 2.0),
                y: floor(viewport.midY - drawH / 2.0),
                width: drawW,
                height: drawH
            )

            if let cgImg = previewImage {
                ctx.saveGState()
                let clipPath = NSBezierPath(roundedRect: winDrawRect, xRadius: 5, yRadius: 5)
                clipPath.addClip()
                ctx.interpolationQuality = .high
                ctx.draw(cgImg, in: winDrawRect)
                ctx.restoreGState()

                let winFramePath = NSBezierPath(roundedRect: winDrawRect, xRadius: 5, yRadius: 5)
                winFramePath.lineWidth = 1.0
                NSColor(calibratedWhite: 0.58, alpha: 0.45).setStroke()
                winFramePath.stroke()

                // Subtle top-left LIVE stream badge
                let liveBadgeText = isLiveInFlight ? "LIVE" : "LIVE HOLD"
                let liveColor = isLiveInFlight
                    ? NSColor(calibratedRed: 0.35, green: 1.0, blue: 0.55, alpha: 1.0)
                    : NSColor(calibratedWhite: 0.88, alpha: 0.92)
                let liveAttrs: [NSAttributedString.Key: Any] = [
                    .font: NSFont.monospacedSystemFont(ofSize: 8.5, weight: .bold),
                    .foregroundColor: liveColor
                ]
                let liveStr = NSAttributedString(string: liveBadgeText, attributes: liveAttrs)
                let liveSz = liveStr.size()
                let liveRect = NSRect(
                    x: winDrawRect.minX + 6,
                    y: winDrawRect.maxY - liveSz.height - 8,
                    width: ceil(liveSz.width) + 19,
                    height: ceil(liveSz.height) + 4
                )
                let liveBg = NSBezierPath(roundedRect: liveRect, xRadius: 4, yRadius: 4)
                NSColor(calibratedRed: 0.04, green: 0.06, blue: 0.09, alpha: 0.78).setFill()
                liveBg.fill()
                liveColor.setFill()
                NSBezierPath(ovalIn: NSRect(x: liveRect.minX + 5, y: liveRect.midY - 2.5, width: 5, height: 5)).fill()
                liveStr.draw(at: NSPoint(x: liveRect.minX + 14, y: liveRect.minY + 2))

                // Draw Virtual Cursor & pulsing target reticle ONLY when an actual target coordinate exists
                let coordW = max(1.0, coordRect.width)
                let coordH = max(1.0, coordRect.height)
                if let cpt = cursorPt {
                    let rawX = (cpt.x - coordRect.origin.x) / coordW
                    let rawY = (cpt.y - coordRect.origin.y) / coordH
                    if rawX >= -0.02 && rawX <= 1.02 && rawY >= -0.02 && rawY <= 1.02 {
                        let normX = min(0.98, max(0.02, rawX))
                        let normY = min(0.98, max(0.02, rawY))
                        let curX = winDrawRect.minX + normX * winDrawRect.width
                        let curY = winDrawRect.maxY - normY * winDrawRect.height

                        let pulseR: CGFloat = 7.0 + CGFloat(spinnerPhase % 4) * 2.6
                        let pulseRing = NSBezierPath(ovalIn: NSRect(x: curX - pulseR, y: curY - pulseR, width: pulseR * 2, height: pulseR * 2))
                        pulseRing.lineWidth = 1.8
                        NSColor(calibratedRed: 0.20, green: 0.96, blue: 0.46, alpha: 0.88).setStroke()
                        pulseRing.stroke()

                        let curDot = NSBezierPath(ovalIn: NSRect(x: curX - 4.0, y: curY - 4.0, width: 8.0, height: 8.0))
                        NSColor(calibratedRed: 0.18, green: 0.95, blue: 0.42, alpha: 1.0).setFill()
                        curDot.fill()
                        NSColor.white.setStroke()
                        curDot.lineWidth = 1.3
                        curDot.stroke()

                        let cleanCurLbl = cleanDisplayText(cursorLabel)
                        let cleanOp = cleanDisplayText(op)
                        let tagText = cleanCurLbl.isEmpty ? cleanOp : (cleanOp.isEmpty ? cleanCurLbl : "\(cleanOp): \(cleanCurLbl)")
                        if !tagText.isEmpty {
                            let shortTag = tagText.count > 26 ? String(tagText.prefix(25)) + "…" : tagText
                            let tagAttrs: [NSAttributedString.Key: Any] = [
                                .font: NSFont.systemFont(ofSize: 9.5, weight: .bold),
                                .foregroundColor: NSColor.white
                            ]
                            let tagStr = NSAttributedString(string: shortTag, attributes: tagAttrs)
                            let tagSz = tagStr.size()
                            let tagW = ceil(tagSz.width) + 10
                            let tagH: CGFloat = 15
                            let offset = pulseR + 3.0
                            let tx: CGFloat
                            let ty: CGFloat
                            if curX + offset + tagW <= stage.maxX - 4 {
                                tx = curX + offset
                                ty = min(viewport.maxY - tagH - 2, max(viewport.minY + 2, curY - tagH / 2))
                            } else if curX - offset - tagW >= stage.minX + 4 {
                                tx = curX - offset - tagW
                                ty = min(viewport.maxY - tagH - 2, max(viewport.minY + 2, curY - tagH / 2))
                            } else {
                                tx = min(stage.maxX - tagW - 4, max(stage.minX + 4, curX - tagW / 2))
                                ty = min(viewport.maxY - tagH - 2, max(viewport.minY + 2, curY + offset))
                            }
                            let tagRect = NSRect(x: tx, y: ty, width: tagW, height: tagH)
                            let tagBg = NSBezierPath(roundedRect: tagRect, xRadius: 4, yRadius: 4)
                            NSColor(calibratedRed: 0.06, green: 0.38, blue: 0.18, alpha: 0.94).setFill()
                            tagBg.fill()
                            tagBg.lineWidth = 0.8
                            NSColor(calibratedRed: 0.28, green: 0.96, blue: 0.48, alpha: 0.85).setStroke()
                            tagBg.stroke()
                            tagStr.draw(at: NSPoint(x: tagRect.minX + 5, y: tagRect.minY + (tagH - tagSz.height) / 2))
                        }
                    }
                }
            } else {
                // Honest waiting state while first live pixel frame arrives (no fake wireframe mock)
                let emptyRect = viewport.insetBy(dx: 4, dy: 4)
                let emptyPath = NSBezierPath(roundedRect: emptyRect, xRadius: 6, yRadius: 6)
                NSColor(calibratedRed: 0.07, green: 0.09, blue: 0.12, alpha: 1.0).setFill()
                emptyPath.fill()
                emptyPath.lineWidth = 1.0
                NSColor(calibratedWhite: 0.30, alpha: 0.50).setStroke()
                emptyPath.stroke()

                let msg: String
                if surface == "app" && !CGPreflightScreenCaptureAccess() {
                    msg = "Screen Recording denied. Check System Settings > Privacy & Security > Screen & System Audio Recording, verify the app macOS identifies and allow it only if trusted, then restart the host or run fmu --reset"
                } else {
                    let tgt = cleanDisplayText(target.isEmpty ? "screen" : target)
                    msg = "Connecting live pixel stream for \(tgt)…"
                }
                let mStyle = NSMutableParagraphStyle()
                mStyle.alignment = .center
                mStyle.lineBreakMode = .byWordWrapping
                let mAttrs: [NSAttributedString.Key: Any] = [
                    .font: NSFont.systemFont(ofSize: 11.0, weight: .medium),
                    .foregroundColor: NSColor(calibratedWhite: 0.72, alpha: 0.92),
                    .paragraphStyle: mStyle
                ]
                let mStr = NSAttributedString(string: msg, attributes: mAttrs)
                let boxW = max(40, emptyRect.width - 24)
                let mBounds = mStr.boundingRect(
                    with: NSSize(width: boxW, height: max(24, emptyRect.height - 20)),
                    options: [.usesLineFragmentOrigin, .usesFontLeading]
                )
                let drawH = min(max(20, emptyRect.height - 16), ceil(mBounds.height) + 4)
                mStr.draw(
                    in: NSRect(
                        x: emptyRect.minX + 12,
                        y: emptyRect.midY - drawH / 2,
                        width: boxW,
                        height: drawH
                    )
                )
            }

            // Bottom caption strip inside PiP stage
            let capLeftAttrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 9.5, weight: .semibold),
                .foregroundColor: NSColor(calibratedWhite: 0.78, alpha: 0.95)
            ]
            let capRightAttrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 9.5, weight: (highlightActive || isPreviewHovered) ? .semibold : .medium),
                .foregroundColor: (highlightActive || isPreviewHovered)
                    ? NSColor(calibratedRed: 0.32, green: 0.98, blue: 0.54, alpha: 1.0)
                    : NSColor(calibratedWhite: 0.62, alpha: 0.90)
            ]
            let leftTitle: String
            if surface == "web" || surface == "browser" {
                leftTitle = isHeadlessWeb ? "Headless Tab Stream" : "Live Tab Stream"
            } else {
                leftTitle = "Live App Window"
            }
            let rightTitle = highlightActive
                ? (isHeadlessWeb ? "Active in Headless Stream" : "Highlighted on Screen")
                : (isZoomedPreview ? "Click to highlight · Compact" : "Click to highlight · Expand HD")
            let leftCap = NSAttributedString(string: leftTitle, attributes: capLeftAttrs)
            let rightCap = NSAttributedString(string: rightTitle, attributes: capRightAttrs)
            leftCap.draw(at: NSPoint(x: stage.minX + 8, y: stage.minY + 3))
            let rcSz = rightCap.size()
            rightCap.draw(at: NSPoint(x: stage.maxX - rcSz.width - 8, y: stage.minY + 3))
        }
    }
}

final class MenuBarController: NSObject {
    static let shared = MenuBarController()

    let statusLock = NSLock()
    var statusItem: NSStatusItem?
    var hudPanel: FMUHudPanel?
    var hudView: FMUHudView?
    var highlightPanel: FMUHudPanel?
    var highlightView: FMUHighlightView?
    var pollTimer: Timer?
    var daemonSocketPath: String = "/tmp/fmu-ax.sock"
    let previewQueue = DispatchQueue(label: "fmu.menubar.preview", qos: .utility)

    private var _isStopped: Bool = false
    private var _activeCount: Int = 0
    private var _workStartTime: Double = 0
    private var _lastActiveTime: Double = 0
    private var _justResumedUntil: Double = 0
    private var _highlightUntil: Double = 0
    private var _hudDismissedWhileStopped: Bool = false
    private var _hudDismissedWhileHolding: Bool = false
    private var _liveViewEnabled: Bool = (loadFmuPrefs()["liveView"] as? Bool) ?? true
    private var _showLivePreview: Bool = ProcessInfo.processInfo.environment["FMU_PREVIEW"] != "0" && ((loadFmuPrefs()["livePreview"] as? Bool) ?? true)
    private var _zoomedPreview: Bool = (loadFmuPrefs()["zoomedPreview"] as? Bool) ?? false
    private var _customHudOrigin: NSPoint? = nil
    private var _surface: String = "idle"
    private var _target: String = ""
    private var _op: String = ""
    private var _agent: String = "default"
    private var _stopReason: String = ""
    private var _lastRenderedSignature: String = ""
    private var _previewGeneration: UInt64 = 0
    private var _spinnerPhase: Int = 0
    private var _idleTicks: Int = 0

    private var _targetPid: pid_t = 0
    private var _targetWindowID: CGWindowID = 0
    private var _targetWinRect: CGRect = CGRect(x: 140, y: 90, width: 900, height: 600)
    private var _previewCoordRect: CGRect = CGRect(x: 0, y: 0, width: 900, height: 600)
    private var _isHeadlessWeb: Bool = false
    private var _lastStepCount: Int = 1
    private var _cursorPt: CGPoint?
    private var _cursorLabel: String = ""
    private var _previewImage: CGImage?
    private var _previewCaptureInFlight: Bool = false
    private var _previewForcePending: Bool = false
    private var _lastCaptureTime: Double = 0

    var activeHoldSeconds: Double {
        if let raw = ProcessInfo.processInfo.environment["FMU_ACTIVE_HOLD_SEC"], let val = Double(raw), val >= 0.5 {
            return val
        }
        return 12.0
    }

    var maxInFlightSeconds: Double {
        if let raw = ProcessInfo.processInfo.environment["FMU_MAX_INFLIGHT_SEC"], let val = Double(raw), val >= 1.0 {
            return val
        }
        return 20.0
    }

    var stopFilePath: String {
        return ProcessInfo.processInfo.environment["FMU_STOP_FILE"] ?? "/tmp/fmu-stop.json"
    }

    var runtimeSocketPath: String {
        return ProcessInfo.processInfo.environment["FMU_RUNTIME_SOCK"] ?? "/tmp/fmu-runtime.sock"
    }

    func setup(socketPath: String) {
        self.daemonSocketPath = socketPath
        if ProcessInfo.processInfo.environment["FMU_MENUBAR"] == "0" {
            return
        }
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        self.statusItem = item
        if let btn = item.button {
            btn.target = self
            btn.action = #selector(handleStatusBarClick(_:))
            btn.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }

        // Create non-activating floating top-right HUD pill + Live PiP Mini Window Preview
        let panelRect = NSRect(x: 0, y: 0, width: 368, height: 44)
        let panel = FMUHudPanel(
            contentRect: panelRect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = false

        let view = FMUHudView(frame: panelRect)
        panel.contentView = view
        self.hudPanel = panel
        self.hudView = view

        // Create non-activating click-through neon highlight frame for Target Window Highlight on screen
        let hlRect = NSRect(x: 140, y: 140, width: 640, height: 480)
        let hlPanel = FMUHudPanel(
            contentRect: hlRect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        hlPanel.level = .statusBar
        hlPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        hlPanel.isOpaque = false
        hlPanel.backgroundColor = .clear
        hlPanel.hasShadow = false
        hlPanel.hidesOnDeactivate = false
        hlPanel.ignoresMouseEvents = true

        let hlView = FMUHighlightView(frame: hlRect)
        hlPanel.contentView = hlView
        self.highlightPanel = hlPanel
        self.highlightView = hlView

        _ = checkStopped()
        applyTitleOnMain(force: true)

        let timer = Timer(timeInterval: 0.14, repeats: true) { [weak self] _ in
            self?.tickTimerOnMain()
        }
        RunLoop.main.add(timer, forMode: .common)
        self.pollTimer = timer
    }

    private func truncateLabel(_ s: String, maxChars: Int = 18) -> String {
        let clean = s.trimmingCharacters(in: .whitespacesAndNewlines)
        if clean.count <= maxChars { return clean }
        return String(clean.prefix(maxChars - 1)) + "…"
    }

    private func computeDisplayLocked(now: Double) -> (state: String, plainTitle: String, surface: String, target: String, op: String, agent: String, stopped: Bool, isLiveInFlight: Bool, justResumed: Bool, hudDismissed: Bool, showPreview: Bool, highlightActive: Bool) {
        let hlActive = (_highlightUntil > now)
        if _isStopped {
            return ("stopped", "fmu Stopped · Resume", _surface, _target, _op, _agent, true, false, false, _hudDismissedWhileStopped || !_liveViewEnabled, false, hlActive)
        }
        if _activeCount > 0 && _lastActiveTime > 0 && (now - _lastActiveTime) > maxInFlightSeconds {
            _activeCount = 0
            _lastActiveTime = 0
        }
        let isWorking = (_activeCount > 0) || (_lastActiveTime > 0 && (now - _lastActiveTime) < activeHoldSeconds)
        if isWorking {
            let shortTarget = truncateLabel(_target.isEmpty ? (_surface == "web" ? "Chrome" : "macOS") : _target, maxChars: 18)
            let shortOp = truncateLabel(_op.isEmpty ? "work" : _op, maxChars: 10)
            let title = "fmu Working: \(shortTarget) · \(shortOp) · Stop"
            let isLive = (_activeCount > 0)
            let dismissed = (!isLive && _hudDismissedWhileHolding) || !_liveViewEnabled
            return ("working", title, _surface, _target, _op, _agent, false, isLive, false, dismissed, _showLivePreview, hlActive)
        }
        let justResumed = (_justResumedUntil > now) && _liveViewEnabled
        return ("idle", "fmu Idle", "idle", _target, _op, _agent, false, false, justResumed, false, false, hlActive)
    }

    func dismissStoppedHud() {
        statusLock.lock()
        _hudDismissedWhileStopped = true
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func dismissHoldingHud() {
        statusLock.lock()
        _hudDismissedWhileHolding = true
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func setLiveView(_ enabled: Bool) {
        statusLock.lock()
        _liveViewEnabled = enabled
        _previewGeneration &+= 1
        statusLock.unlock()
        saveFmuPrefs(["liveView": enabled])
        refreshUIAsync(immediateIfMain: true)
    }

    func toggleLivePreview() {
        statusLock.lock()
        _showLivePreview.toggle()
        _previewGeneration &+= 1
        let shown = _showLivePreview
        statusLock.unlock()
        saveFmuPrefs(["livePreview": shown])
        if _showLivePreview {
            maybeCaptureWindowThumbnailAsync(force: true)
        }
        refreshUIAsync(immediateIfMain: true)
    }

    func toggleZoomPreview() {
        statusLock.lock()
        _showLivePreview = true
        _zoomedPreview.toggle()
        _previewGeneration &+= 1
        let zoomedNow = _zoomedPreview
        statusLock.unlock()
        saveFmuPrefs(["livePreview": true, "zoomedPreview": zoomedNow])
        maybeCaptureWindowThumbnailAsync(force: true)
        refreshUIAsync(immediateIfMain: true)
    }

    func setCustomHudOrigin(_ origin: NSPoint?) {
        statusLock.lock()
        _customHudOrigin = origin
        _previewGeneration &+= 1
        statusLock.unlock()
    }

    func resetHudPosition() {
        statusLock.lock()
        _customHudOrigin = nil
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    private func resolveQuartzWindowBounds(pid: pid_t, windowID: CGWindowID, targetHint: String, surface: String) -> (wid: CGWindowID, pid: pid_t, rect: CGRect)? {
        guard let infoList = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] else {
            return nil
        }
        let lowerHint = targetHint.lowercased()
        // 1. Exact windowID match
        if windowID != 0 {
            for entry in infoList {
                let wid = (entry[kCGWindowNumber as String] as? UInt32) ?? 0
                if wid == windowID,
                   let bDict = entry[kCGWindowBounds as String] as? NSDictionary,
                   let r = CGRect(dictionaryRepresentation: bDict), r.width > 80 && r.height > 60 {
                    let ownerPid = (entry[kCGWindowOwnerPID as String] as? pid_t) ?? pid
                    return (wid, ownerPid, r)
                }
            }
        }
        // 2. PID match (pick best/largest real window, avoiding tiny Find bars or floating strips)
        if pid > 0 {
            var best: (wid: CGWindowID, pid: pid_t, rect: CGRect, score: Double)?
            for entry in infoList {
                let ownerPid = (entry[kCGWindowOwnerPID as String] as? pid_t) ?? 0
                let layer = (entry[kCGWindowLayer as String] as? Int) ?? 0
                let wid = (entry[kCGWindowNumber as String] as? UInt32) ?? 0
                guard ownerPid == pid && layer == 0 && wid != 0,
                      let bDict = entry[kCGWindowBounds as String] as? NSDictionary,
                      let r = CGRect(dictionaryRepresentation: bDict), r.width > 80 && r.height > 60 else { continue }
                let winName = (entry[kCGWindowName as String] as? String ?? "").lowercased()
                var score = Double(r.width * r.height)
                if !lowerHint.isEmpty && winName.contains(lowerHint) {
                    score += 5_000_000.0
                }
                if r.width < 200 || r.height < 140 {
                    score *= 0.05
                }
                if best == nil || score > best!.score {
                    best = (wid, ownerPid, r, score)
                }
            }
            if let b = best {
                return (b.wid, b.pid, b.rect)
            }
        }
        // 3. Owner name or Chrome window match (scored so Chrome's 340x82 Find bar is never chosen over the browser window)
        var bestFallback: (wid: CGWindowID, pid: pid_t, rect: CGRect, score: Double)?
        for entry in infoList {
            let layer = (entry[kCGWindowLayer as String] as? Int) ?? 0
            let wid = (entry[kCGWindowNumber as String] as? UInt32) ?? 0
            guard layer == 0 && wid != 0 else { continue }
            let ownerName = (entry[kCGWindowOwnerName as String] as? String ?? "").lowercased()
            let winName = (entry[kCGWindowName as String] as? String ?? "").lowercased()
            let isMatch: Bool
            if surface == "web" || surface == "browser" {
                isMatch = ownerName.contains("chrome") || ownerName.contains("chromium") || (!lowerHint.isEmpty && winName.contains(lowerHint))
            } else {
                isMatch = !lowerHint.isEmpty && (ownerName == lowerHint || ownerName.contains(lowerHint))
            }
            if isMatch,
               let bDict = entry[kCGWindowBounds as String] as? NSDictionary,
               let r = CGRect(dictionaryRepresentation: bDict), r.width > 120 && r.height > 80 {
                let ownerPid = (entry[kCGWindowOwnerPID as String] as? pid_t) ?? 0
                var score = Double(r.width * r.height)
                if !lowerHint.isEmpty && winName.contains(lowerHint) {
                    score += 10_000_000.0
                }
                if r.width < 260 || r.height < 180 {
                    score *= 0.02
                }
                if bestFallback == nil || score > bestFallback!.score {
                    bestFallback = (wid, ownerPid, r, score)
                }
            }
        }
        if let bf = bestFallback {
            return (bf.wid, bf.pid, bf.rect)
        }
        return nil
    }

    func triggerHighlightWindow(duration: Double = 2.2) {
        statusLock.lock()
        let curPid = _targetPid
        let curWid = _targetWindowID
        let curTarget = _target
        let curSurface = _surface
        let headless = _isHeadlessWeb
        statusLock.unlock()

        let resolved = headless ? nil : resolveQuartzWindowBounds(pid: curPid, windowID: curWid, targetHint: curTarget, surface: curSurface)
        statusLock.lock()
        if let res = resolved {
            _targetWindowID = res.wid
            if res.pid > 0 { _targetPid = res.pid }
            _targetWinRect = res.rect
        }
        _highlightUntil = CFAbsoluteTimeGetCurrent() + max(0.5, duration)
        if _lastActiveTime > 0 {
            _lastActiveTime = max(_lastActiveTime, CFAbsoluteTimeGetCurrent())
        }
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func updateAppCursorOnly(cursor: VirtualCursorState?, op: String? = nil) {
        statusLock.lock()
        if let cur = cursor {
            _cursorPt = CGPoint(x: cur.x, y: cur.y)
            _cursorLabel = cur.label
        }
        if let opStr = op, !opStr.isEmpty {
            _op = opStr
        }
        _lastActiveTime = CFAbsoluteTimeGetCurrent()
        _previewGeneration &+= 1
        statusLock.unlock()
        maybeCaptureWindowThumbnailAsync(force: false)
        refreshUIAsync()
    }

    func updateAppWindowPreview(
        pid: pid_t,
        windowID: CGWindowID,
        appName: String,
        winTitle: String,
        winRect: CGRect,
        nodes: [NodeRecord],
        cursor: VirtualCursorState?,
        forceCapture: Bool = false
    ) {
        statusLock.lock()
        let prevPid = _targetPid
        let prevSurf = _surface
        _targetPid = pid
        _isHeadlessWeb = false
        if windowID != 0 {
            _targetWindowID = windowID
        } else if prevPid != pid {
            _targetWindowID = 0
        }
        if winRect.width > 40 && winRect.height > 40 {
            _targetWinRect = winRect
            _previewCoordRect = winRect
        }
        let switchedApp = (prevPid != pid || prevSurf != "app")
        if switchedApp {
            _previewImage = nil
            if cursor == nil {
                _cursorPt = nil
                _cursorLabel = ""
            }
        }
        if let cur = cursor {
            _cursorPt = CGPoint(x: cur.x, y: cur.y)
            _cursorLabel = cur.label
        }
        let needsInitialFrame = (_previewImage == nil)
        _previewGeneration &+= 1
        statusLock.unlock()
        maybeCaptureWindowThumbnailAsync(force: forceCapture || needsInitialFrame)
        refreshUIAsync()
    }

    func pushLiveFrame(
        surface: String,
        target: String,
        op: String,
        cursorX: Int?,
        cursorY: Int?,
        cursorLabel: String?,
        winW: Int?,
        winH: Int?,
        previewPath: String?,
        isHeadless: Bool? = nil
    ) {
        if checkStopped() { return }
        statusLock.lock()
        if !_isStopped && (_activeCount > 0 || _lastActiveTime > 0) {
            _lastActiveTime = CFAbsoluteTimeGetCurrent()
        }
        if !surface.isEmpty && _surface == "idle" {
            _surface = surface
        }
        if !target.isEmpty {
            _target = target
        }
        if !op.isEmpty {
            _op = op
        }
        if let hl = isHeadless {
            _isHeadlessWeb = hl
        }
        if let cx = cursorX, let cy = cursorY {
            _cursorPt = CGPoint(x: cx, y: cy)
        }
        if let cl = cursorLabel {
            _cursorLabel = cl
        }
        if let w = winW, let h = winH, w > 100, h > 80 {
            _previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
        }
        _previewGeneration &+= 1
        statusLock.unlock()

        updateWebWindowPreview(
            target: target,
            op: op,
            cursorX: cursorX,
            cursorY: cursorY,
            cursorLabel: cursorLabel,
            winW: winW,
            winH: winH,
            previewPath: previewPath,
            previewNodes: nil,
            isHeadless: isHeadless
        )
    }

    func updateWebWindowPreview(
        target: String,
        op: String,
        cursorX: Int?,
        cursorY: Int?,
        cursorLabel: String?,
        winW: Int?,
        winH: Int?,
        previewPath: String?,
        previewNodes: [PreviewNodeSpec]? = nil,
        isHeadless: Bool? = nil
    ) {
        statusLock.lock()
        if let hl = isHeadless {
            _isHeadlessWeb = hl
        }
        if let cx = cursorX, let cy = cursorY {
            _cursorPt = CGPoint(x: cx, y: cy)
        }
        if let cl = cursorLabel {
            _cursorLabel = cl
        }
        if let w = winW, let h = winH, w > 100, h > 80 {
            _previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
        }
        _previewGeneration &+= 1
        statusLock.unlock()

        if let path = previewPath, !path.isEmpty, FileManager.default.fileExists(atPath: path) {
            previewQueue.async { [weak self] in
                guard let self = self else { return }
                let url = URL(fileURLWithPath: path) as CFURL
                if let src = CGImageSourceCreateWithURL(url, nil),
                   let img = CGImageSourceCreateImageAtIndex(src, 0, nil) {
                    self.statusLock.lock()
                    self._previewImage = img
                    if self._previewCoordRect.width <= 100 {
                        self._previewCoordRect = CGRect(x: 0, y: 0, width: img.width, height: img.height)
                    }
                    self._previewGeneration &+= 1
                    self.statusLock.unlock()
                    self.refreshUIAsync()
                }
            }
        }
    }

    private func maybeCaptureWindowThumbnailAsync(force: Bool = false) {
        if ProcessInfo.processInfo.environment["FMU_PREVIEW"] == "0" { return }
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        if !_liveViewEnabled || !_showLivePreview || _isStopped || _surface == "web" || _surface == "browser" || _surface == "parallel" || _surface == "idle" {
            statusLock.unlock()
            return
        }
        if _previewCaptureInFlight {
            if force {
                _previewForcePending = true
            }
            statusLock.unlock()
            return
        }
        if !force && (now - _lastCaptureTime) < 0.16 {
            statusLock.unlock()
            return
        }
        _previewCaptureInFlight = true
        _previewForcePending = false
        _lastCaptureTime = now
        let pid = _targetPid
        let wid = _targetWindowID
        let targetHint = _target
        let surface = _surface
        let zoomed = _zoomedPreview
        statusLock.unlock()

        previewQueue.async { [weak self] in
            guard let self = self else { return }
            var shouldRunFollowup = false
            defer {
                self.statusLock.lock()
                self._previewCaptureInFlight = false
                if self._previewForcePending {
                    self._previewForcePending = false
                    shouldRunFollowup = true
                }
                self.statusLock.unlock()
                if shouldRunFollowup {
                    self.maybeCaptureWindowThumbnailAsync(force: true)
                }
            }
            var captured: CGImage?
            var resolvedRect: CGRect?
            var resolvedWid: CGWindowID = wid
            if let qMatch = self.resolveQuartzWindowBounds(pid: pid, windowID: wid, targetHint: targetHint, surface: surface) {
                resolvedWid = qMatch.wid
                resolvedRect = qMatch.rect
            }
            if #available(macOS 14.0, *), CGPreflightScreenCaptureAccess() {
                let sem = DispatchSemaphore(value: 0)
                let lowerHint = targetHint.lowercased()
                Task {
                    defer { sem.signal() }
                    guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false) else { return }
                    var targetWin = content.windows.first(where: { resolvedWid != 0 && $0.windowID == resolvedWid && $0.frame.width > 80 && $0.frame.height > 60 })
                    if targetWin == nil && pid > 0 {
                        let pidWins = content.windows.filter { $0.owningApplication?.processID == pid && $0.frame.width > 80 && $0.frame.height > 60 }
                        targetWin = pidWins.max(by: { a, b in
                            let aTitle = (a.title ?? "").lowercased()
                            let bTitle = (b.title ?? "").lowercased()
                            let aBonus = (!lowerHint.isEmpty && aTitle.contains(lowerHint)) ? 5_000_000.0 : 0.0
                            let bBonus = (!lowerHint.isEmpty && bTitle.contains(lowerHint)) ? 5_000_000.0 : 0.0
                            return (Double(a.frame.width * a.frame.height) + aBonus) < (Double(b.frame.width * b.frame.height) + bBonus)
                        })
                    }
                    guard let win = targetWin else { return }
                    resolvedRect = win.frame
                    resolvedWid = win.windowID
                    let filter = SCContentFilter(desktopIndependentWindow: win)
                    let cfg = SCStreamConfiguration()
                    let nativeScale = max(1.0, Double(filter.pointPixelScale))
                    let maxPixelW = zoomed ? 1160.0 : 720.0
                    let capScale = min(nativeScale, maxPixelW / max(1.0, Double(win.frame.width)))
                    cfg.width = max(80, Int((Double(win.frame.width) * capScale).rounded()))
                    cfg.height = max(60, Int((Double(win.frame.height) * capScale).rounded()))
                    cfg.scalesToFit = true
                    cfg.ignoreShadowsSingleWindow = true
                    cfg.showsCursor = false
                    captured = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
                }
                _ = sem.wait(timeout: .now() + 0.8)
            }
            if captured != nil || resolvedRect != nil {
                self.statusLock.lock()
                if self._surface == surface {
                    if let img = captured {
                        self._previewImage = img
                    }
                    if let r = resolvedRect, r.width > 80 {
                        self._targetWinRect = r
                        if surface == "app" {
                            self._previewCoordRect = r
                        }
                    }
                    if resolvedWid != 0 {
                        self._targetWindowID = resolvedWid
                    }
                    self._previewGeneration &+= 1
                }
                self.statusLock.unlock()
                self.refreshUIAsync()
            }
        }
    }

    func checkStopped() -> Bool {
        let fileExists = FileManager.default.fileExists(atPath: stopFilePath)
        statusLock.lock()
        let prev = _isStopped
        if fileExists != prev {
            _isStopped = fileExists
            if fileExists {
                _activeCount = 0
                _highlightUntil = 0
                _hudDismissedWhileStopped = false
                if _stopReason.isEmpty {
                    _stopReason = "User stopped fmu"
                }
            } else {
                _stopReason = ""
                _hudDismissedWhileStopped = false
            }
            _previewGeneration &+= 1
            statusLock.unlock()
            refreshUIAsync()
            return fileExists
        }
        statusLock.unlock()
        return fileExists
    }

    func triggerStop(reason: String = "User clicked Stop in macOS menu bar") {
        let payload = "{\"stopped\":true,\"ts\":\(Date().timeIntervalSince1970),\"reason\":\"\(reason)\"}\n"
        try? payload.write(toFile: stopFilePath, atomically: true, encoding: .utf8)
        statusLock.lock()
        _isStopped = true
        _activeCount = 0
        _highlightUntil = 0
        _hudDismissedWhileStopped = false
        _hudDismissedWhileHolding = false
        _justResumedUntil = 0
        _stopReason = reason
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func triggerResume() {
        unlink(stopFilePath)
        statusLock.lock()
        let wasStopped = _isStopped
        _isStopped = false
        _stopReason = ""
        _activeCount = 0
        _lastActiveTime = 0
        _highlightUntil = 0
        _hudDismissedWhileStopped = false
        _hudDismissedWhileHolding = false
        if wasStopped {
            _justResumedUntil = CFAbsoluteTimeGetCurrent() + 1.2
        }
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func performPrimaryClick() {
        if checkStopped() {
            triggerResume()
        } else {
            triggerStop(reason: "User clicked Stop in macOS menu bar")
        }
    }

    func beginWork(
        surface: String,
        target: String,
        op: String,
        stepCount: Int,
        agent: String,
        cursorX: Int? = nil,
        cursorY: Int? = nil,
        cursorLabel: String? = nil,
        winW: Int? = nil,
        winH: Int? = nil,
        previewPath: String? = nil,
        previewNodes: [PreviewNodeSpec]? = nil,
        isHeadless: Bool? = nil
    ) {
        if checkStopped() { return }
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        if _activeCount == 0 {
            _workStartTime = now
        }
        _activeCount += 1
        _lastActiveTime = now
        _justResumedUntil = 0
        _hudDismissedWhileHolding = false
        if stepCount > 0 {
            _lastStepCount = stepCount
        }
        let newSurf = surface.isEmpty ? "app" : surface
        if newSurf != _surface && newSurf != "parallel" && _surface != "parallel" {
            _previewImage = nil
            _cursorPt = nil
            _cursorLabel = ""
            if newSurf == "web" {
                _targetPid = 0
                _targetWindowID = 0
            }
        } else if !target.isEmpty && target != _target {
            if newSurf == "app" {
                _previewImage = nil
                _cursorPt = nil
                _cursorLabel = ""
            } else if newSurf == "web" && cursorX == nil && cursorY == nil {
                _cursorPt = nil
                _cursorLabel = ""
            }
        }
        _surface = newSurf
        if let hl = isHeadless { _isHeadlessWeb = hl }
        if !target.isEmpty { _target = target }
        if !op.isEmpty { _op = op }
        if !agent.isEmpty { _agent = agent }
        if let cx = cursorX, let cy = cursorY {
            _cursorPt = CGPoint(x: cx, y: cy)
        }
        if let cl = cursorLabel {
            _cursorLabel = cl
        }
        if let w = winW, let h = winH, w > 100, h > 80 {
            _previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
        }
        _previewGeneration &+= 1
        statusLock.unlock()
        if newSurf == "web" {
            updateWebWindowPreview(
                target: target,
                op: op,
                cursorX: cursorX,
                cursorY: cursorY,
                cursorLabel: cursorLabel,
                winW: winW,
                winH: winH,
                previewPath: previewPath,
                previewNodes: previewNodes,
                isHeadless: isHeadless
            )
        }
        refreshUIAsync()
    }

    func updateWorkOp(_ op: String) {
        if op.isEmpty || checkStopped() { return }
        statusLock.lock()
        _lastActiveTime = CFAbsoluteTimeGetCurrent()
        _op = op
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync()
    }

    func endWork(
        surface: String,
        target: String,
        op: String,
        stepCount: Int? = nil,
        forceIdle: Bool = false,
        cursorX: Int? = nil,
        cursorY: Int? = nil,
        cursorLabel: String? = nil,
        winW: Int? = nil,
        winH: Int? = nil,
        previewPath: String? = nil,
        previewNodes: [PreviewNodeSpec]? = nil,
        isHeadless: Bool? = nil
    ) {
        statusLock.lock()
        _activeCount = max(0, _activeCount - 1)
        if let sc = stepCount, sc > 0 {
            _lastStepCount = sc
        }
        if forceIdle {
            _activeCount = 0
            _lastActiveTime = 0
            _hudDismissedWhileHolding = false
        } else {
            _lastActiveTime = CFAbsoluteTimeGetCurrent()
            if !surface.isEmpty && !(surface == "parallel" && (_surface == "web" || _surface == "app")) {
                _surface = surface
            }
        }
        if let hl = isHeadless { _isHeadlessWeb = hl }
        if !target.isEmpty && !(surface == "parallel" && !_target.isEmpty) { _target = target }
        if !op.isEmpty { _op = op }
        if let cx = cursorX, let cy = cursorY {
            _cursorPt = CGPoint(x: cx, y: cy)
        }
        if let cl = cursorLabel {
            _cursorLabel = cl
        }
        if let w = winW, let h = winH, w > 100, h > 80 {
            _previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
        }
        _previewGeneration &+= 1
        statusLock.unlock()
        if !forceIdle && surface == "web" && (previewPath != nil || cursorX != nil) {
            updateWebWindowPreview(
                target: target,
                op: op,
                cursorX: cursorX,
                cursorY: cursorY,
                cursorLabel: cursorLabel,
                winW: winW,
                winH: winH,
                previewPath: previewPath,
                previewNodes: previewNodes,
                isHeadless: isHeadless
            )
        }
        refreshUIAsync()
    }

    func statusLine() -> String {
        _ = checkStopped()
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        let info = computeDisplayLocked(now: now)
        let visible = (statusItem != nil)
        let hudVis = (info.state == "working" && !info.hudDismissed) || (info.state == "stopped" && !info.hudDismissed) || (info.state == "idle" && info.justResumed)
        let prevVis = hudVis && info.showPreview
        let hlVis = info.highlightActive
        let hasFrame = (_previewImage != nil)
        let zoomed = _zoomedPreview
        let liveViewOn = _liveViewEnabled
        statusLock.unlock()
        let escTarget = info.target.replacingOccurrences(of: "\"", with: "'")
        let escTitle = info.plainTitle.replacingOccurrences(of: "\"", with: "'")
        return "# fmu-menubar state=\"\(info.state)\" title=\"\(escTitle)\" stopped=\(info.stopped ? "true" : "false") surface=\"\(info.surface)\" target=\"\(escTarget)\" op=\"\(info.op)\" agent=\"\(info.agent)\" visible=\(visible ? "true" : "false") hud=\(hudVis ? "true" : "false") preview=\(prevVis ? "true" : "false") hasFrame=\(hasFrame ? "true" : "false") zoomed=\(zoomed ? "true" : "false") highlight=\(hlVis ? "true" : "false") liveView=\(liveViewOn ? "true" : "false") axTrusted=\(AXIsProcessTrusted() ? "true" : "false") screenCapture=\(CGPreflightScreenCaptureAccess() ? "true" : "false") pid=\(getpid())"
    }

    private func refreshUIAsync(immediateIfMain: Bool = false) {
        if immediateIfMain && Thread.isMainThread {
            applyTitleOnMain(force: false)
        } else {
            DispatchQueue.main.async { [weak self] in
                self?.applyTitleOnMain(force: false)
            }
        }
    }

    private func tickTimerOnMain() {
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        if _activeCount > 0 && _lastActiveTime > 0 && (now - _lastActiveTime) > maxInFlightSeconds {
            _activeCount = 0
            _lastActiveTime = 0
        }
        let isIdleQuiet = (
            _activeCount == 0
            && !_isStopped
            && _highlightUntil <= now
            && _justResumedUntil <= now
            && (_lastActiveTime == 0 || (now - _lastActiveTime) >= activeHoldSeconds + 0.2)
        )
        statusLock.unlock()
        if isIdleQuiet {
            _idleTicks = (_idleTicks + 1) % 7
            if _idleTicks != 0 {
                return
            }
        } else {
            _idleTicks = 0
        }
        _ = checkStopped()
        statusLock.lock()
        let info = computeDisplayLocked(now: now)
        if info.state == "working" || info.highlightActive {
            _spinnerPhase = (_spinnerPhase + 1) % 8
        }
        statusLock.unlock()
        if info.state == "working" {
            maybeCaptureWindowThumbnailAsync()
        }
        applyTitleOnMain(force: info.state == "working" || info.highlightActive)
    }

    private func renderMenuBarImage(
        state: String,
        shortTarget: String,
        spinnerPhase: Int,
        appearance: NSAppearance?
    ) -> NSImage {
        let statusLabel: String
        let ctaLabel: String
        let ctaIcon: FMUIcon
        let ctaBgColor: NSColor
        let capsuleFill: NSColor
        let capsuleBorder: NSColor

        let primaryTextColor = NSColor.white

        if state == "stopped" {
            statusLabel = "fmu Stopped"
            ctaLabel = "Resume"
            ctaIcon = .play
            ctaBgColor = NSColor(calibratedRed: 0.16, green: 0.68, blue: 0.29, alpha: 1.0)
            capsuleFill = NSColor(calibratedRed: 0.26, green: 0.08, blue: 0.08, alpha: 0.94)
            capsuleBorder = NSColor(calibratedRed: 0.98, green: 0.30, blue: 0.26, alpha: 0.90)
        } else if state == "working" {
            let cleanTgt = truncateLabel(shortTarget, maxChars: 12)
            statusLabel = cleanTgt.isEmpty ? "fmu Working" : "fmu · \(cleanTgt)"
            ctaLabel = "Stop"
            ctaIcon = .stop
            ctaBgColor = NSColor(calibratedRed: 0.94, green: 0.20, blue: 0.18, alpha: 1.0)
            capsuleFill = NSColor(calibratedRed: 0.06, green: 0.20, blue: 0.11, alpha: 0.94)
            capsuleBorder = NSColor(calibratedRed: 0.22, green: 0.88, blue: 0.40, alpha: 0.92)
        } else {
            statusLabel = "fmu Idle"
            ctaLabel = ""
            ctaIcon = .stop
            ctaBgColor = .clear
            capsuleFill = NSColor(calibratedRed: 0.11, green: 0.13, blue: 0.16, alpha: 0.90)
            capsuleBorder = NSColor(calibratedWhite: 0.45, alpha: 0.65)
        }

        let statusFont = NSFont.systemFont(ofSize: 11.5, weight: state == "idle" ? .medium : .semibold)
        let statusAttrs: [NSAttributedString.Key: Any] = [
            .font: statusFont,
            .foregroundColor: state == "idle" ? primaryTextColor.withAlphaComponent(0.85) : primaryTextColor
        ]
        let statusAttrStr = NSAttributedString(string: statusLabel, attributes: statusAttrs)
        let statusSz = statusAttrStr.size()

        let hasCta = !ctaLabel.isEmpty
        let ctaFont = NSFont.systemFont(ofSize: 10.5, weight: .bold)
        let ctaAttrs: [NSAttributedString.Key: Any] = [
            .font: ctaFont,
            .foregroundColor: NSColor.white
        ]
        let ctaAttrStr = NSAttributedString(string: ctaLabel, attributes: ctaAttrs)
        let ctaSz = ctaAttrStr.size()

        let leftIconSpace: CGFloat = 20
        let ctaPadX: CGFloat = 10
        let ctaW = hasCta ? (ceil(ctaSz.width) + ctaPadX + 11) : 0
        let ctaH: CGFloat = 15
        let totalW = hasCta
            ? (leftIconSpace + ceil(statusSz.width) + 7 + ctaW + 5)
            : (leftIconSpace + ceil(statusSz.width) + 8)
        let totalH: CGFloat = 22

        let img = NSImage(size: NSSize(width: totalW, height: totalH), flipped: false) { rect in
            let outerRect = rect.insetBy(dx: 1.0, dy: 2.0)
            let outerPath = NSBezierPath(roundedRect: outerRect, xRadius: 6.0, yRadius: 6.0)
            capsuleFill.setFill()
            outerPath.fill()
            outerPath.lineWidth = 1.0
            capsuleBorder.setStroke()
            outerPath.stroke()

            let midY = rect.midY
            let dotCenter = CGPoint(x: 11.0, y: midY)

            if state == "stopped" {
                let circle = NSBezierPath(ovalIn: NSRect(x: dotCenter.x - 4.8, y: dotCenter.y - 4.8, width: 9.6, height: 9.6))
                NSColor(calibratedRed: 1.0, green: 0.23, blue: 0.19, alpha: 1.0).setFill()
                circle.fill()
                let sq = NSBezierPath(rect: NSRect(x: dotCenter.x - 2.0, y: dotCenter.y - 2.0, width: 4.0, height: 4.0))
                NSColor.white.setFill()
                sq.fill()
            } else if state == "working" {
                let ring = NSBezierPath(ovalIn: NSRect(x: dotCenter.x - 5.2, y: dotCenter.y - 5.2, width: 10.4, height: 10.4))
                ring.lineWidth = 1.4
                NSColor(calibratedRed: 0.19, green: 0.82, blue: 0.35, alpha: 0.30).setStroke()
                ring.stroke()

                let startDeg = CGFloat((spinnerPhase * 45) % 360)
                let arc = NSBezierPath()
                arc.appendArc(withCenter: dotCenter, radius: 5.2, startAngle: startDeg, endAngle: startDeg + 220.0, clockwise: false)
                arc.lineWidth = 1.8
                arc.lineCapStyle = .round
                NSColor(calibratedRed: 0.18, green: 0.88, blue: 0.38, alpha: 1.0).setStroke()
                arc.stroke()

                let centerDot = NSBezierPath(ovalIn: NSRect(x: dotCenter.x - 2.4, y: dotCenter.y - 2.4, width: 4.8, height: 4.8))
                NSColor(calibratedRed: 0.18, green: 0.88, blue: 0.38, alpha: 1.0).setFill()
                centerDot.fill()
            } else {
                let idleDot = NSBezierPath(ovalIn: NSRect(x: dotCenter.x - 3.6, y: dotCenter.y - 3.6, width: 7.2, height: 7.2))
                primaryTextColor.withAlphaComponent(0.42).setFill()
                idleDot.fill()
            }

            // Draw status text
            statusAttrStr.draw(at: NSPoint(x: leftIconSpace, y: midY - statusSz.height / 2.0))

            // Draw CTA button pill inside right side of menu bar item only when working or stopped
            if hasCta {
                let ctaX = leftIconSpace + ceil(statusSz.width) + 6.0
                let ctaRect = NSRect(x: ctaX, y: midY - ctaH / 2.0, width: ctaW, height: ctaH)
                let ctaPath = NSBezierPath(roundedRect: ctaRect, xRadius: 4.5, yRadius: 4.5)
                ctaBgColor.setFill()
                ctaPath.fill()

                drawIconLabel(ctaIcon, ctaAttrStr, centeredIn: ctaRect, iconSize: 7, color: .white)
            }
            return true
        }
        img.isTemplate = false
        return img
    }

    private func positionAndUpdateHudOnMain(
        info: (state: String, plainTitle: String, surface: String, target: String, op: String, agent: String, stopped: Bool, isLiveInFlight: Bool, justResumed: Bool, hudDismissed: Bool, showPreview: Bool, highlightActive: Bool),
        spinnerPhase: Int
    ) {
        guard let panel = hudPanel, let view = hudView else { return }
        if ProcessInfo.processInfo.environment["FMU_HUD"] == "0" {
            panel.orderOut(nil)
            highlightPanel?.orderOut(nil)
            return
        }

        statusLock.lock()
        let startTs = _workStartTime
        let prevImg = _previewImage
        let winR = _targetWinRect
        let coordR = _previewCoordRect
        let headlessWeb = _isHeadlessWeb
        let stepCnt = _lastStepCount
        let curPt = _cursorPt
        let curLbl = _cursorLabel
        let zoomed = _zoomedPreview
        let customOrigin = _customHudOrigin
        statusLock.unlock()

        // 1. Update on-screen Target Window Highlight frame if active (only when an on-screen window exists)
        if let hlPanel = highlightPanel, let hlView = highlightView {
            let canHighlightScreen = info.highlightActive && !info.stopped && !(info.surface == "web" && headlessWeb)
            if canHighlightScreen {
                let primaryH = NSScreen.screens.first?.frame.height ?? 900.0
                let qRect = (winR.width > 80 && winR.height > 60) ? winR : CGRect(x: 160, y: 120, width: 800, height: 560)
                let pad: CGFloat = 6.0
                let appKitRect = NSRect(
                    x: qRect.origin.x - pad,
                    y: primaryH - qRect.origin.y - qRect.height - pad,
                    width: qRect.width + pad * 2.0,
                    height: qRect.height + pad * 2.0
                )
                hlView.targetLabel = info.target
                hlView.opLabel = info.op
                hlView.cursorLabel = curLbl
                if let cpt = curPt {
                    if info.surface == "app" && cpt.x >= qRect.origin.x && cpt.x <= qRect.maxX && cpt.y >= qRect.origin.y && cpt.y <= qRect.maxY {
                        hlView.cursorLocalPt = CGPoint(x: cpt.x - qRect.origin.x + pad, y: cpt.y - qRect.origin.y + pad)
                    } else if coordR.width > 0 && coordR.height > 0 {
                        let nx = (cpt.x - coordR.origin.x) / coordR.width
                        let ny = (cpt.y - coordR.origin.y) / coordR.height
                        if nx >= 0 && nx <= 1 && ny >= 0 && ny <= 1 {
                            hlView.cursorLocalPt = CGPoint(x: nx * qRect.width + pad, y: ny * qRect.height + pad)
                        } else {
                            hlView.cursorLocalPt = nil
                        }
                    } else {
                        hlView.cursorLocalPt = nil
                    }
                } else {
                    hlView.cursorLocalPt = nil
                }
                hlView.pulsePhase = spinnerPhase
                hlView.needsDisplay = true
                hlPanel.setFrame(appKitRect, display: true)
                if !hlPanel.isVisible {
                    hlPanel.orderFrontRegardless()
                }
            } else if hlPanel.isVisible {
                hlPanel.orderOut(nil)
            }
        }

        // 2. Update Top-Right Floating HUD + Live Pixel Monitor
        let shouldShowHud = (info.state == "working" && !info.hudDismissed)
            || (info.state == "stopped" && !info.hudDismissed)
            || (info.state == "idle" && info.justResumed)

        if !shouldShowHud {
            if panel.isVisible {
                panel.orderOut(nil)
            }
            return
        }

        let showPrev = (info.state == "working") && info.showPreview
        view.state = info.state
        view.isLiveInFlight = info.isLiveInFlight
        view.elapsedSec = (info.isLiveInFlight && startTs > 0) ? max(0.0, CFAbsoluteTimeGetCurrent() - startTs) : 0.0
        view.stepCount = stepCnt
        view.surface = info.surface
        view.target = info.target
        view.op = info.op
        view.spinnerPhase = spinnerPhase
        view.justResumed = info.justResumed
        view.showPreview = showPrev
        view.isZoomedPreview = zoomed
        view.highlightActive = info.highlightActive
        view.isHeadlessWeb = (info.surface == "web" && headlessWeb)
        view.previewImage = prevImg
        view.coordRect = coordR
        view.cursorPt = curPt
        view.cursorLabel = curLbl
        view.agentLabel = info.agent
        view.needsDisplay = true

        let screen = statusItem?.button?.window?.screen ?? NSScreen.main ?? NSScreen.screens.first
        if let scr = screen {
            let vis = scr.visibleFrame
            let hudW: CGFloat
            let hudH: CGFloat
            if !showPrev {
                hudW = 388
                hudH = 44
            } else {
                let rawAspect: CGFloat
                if let img = prevImg, img.height > 0 {
                    rawAspect = CGFloat(img.width) / CGFloat(img.height)
                } else if coordR.height > 0 && coordR.width > 0 {
                    rawAspect = coordR.width / coordR.height
                } else {
                    rawAspect = 16.0 / 10.0
                }
                let aspect = min(2.35, max(0.72, rawAspect))
                let targetW: CGFloat = zoomed ? 740 : 460
                let clampedW = min(vis.width - 20, targetW)
                let idealStageH = (clampedW - 16.0) / aspect
                let minStageH: CGFloat = zoomed ? 280 : 188
                let maxStageH: CGFloat = zoomed ? 470 : 284
                let stageH = min(maxStageH, max(minStageH, idealStageH))
                hudW = round(clampedW)
                hudH = min(vis.height - 20, round(stageH + 76.0))
            }

            let x: CGFloat
            let y: CGFloat
            if let custom = customOrigin {
                x = min(vis.maxX - hudW - 6, max(vis.minX + 6, custom.x))
                y = min(vis.maxY - hudH - 6, max(vis.minY + 6, custom.y))
            } else {
                var anchorX = vis.maxX - hudW - 14
                if let btnWin = statusItem?.button?.window {
                    let btnFrame = btnWin.frame
                    anchorX = min(vis.maxX - hudW - 10, max(vis.minX + 10, btnFrame.maxX - hudW))
                }
                x = anchorX
                y = vis.maxY - hudH - 6
            }
            panel.setFrame(NSRect(x: x, y: y, width: hudW, height: hudH), display: true)
        }
        if !panel.isVisible {
            panel.orderFrontRegardless()
        }
    }

    private func applyTitleOnMain(force: Bool) {
        guard let btn = statusItem?.button else { return }
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        let info = computeDisplayLocked(now: now)
        let phase = _spinnerPhase
        let gen = _previewGeneration
        let zoomed = _zoomedPreview
        let sig = "\(info.state)|\(info.plainTitle)|\(info.isLiveInFlight)|\(info.justResumed)|\(info.hudDismissed)|\(info.showPreview)|\(info.highlightActive)|\(zoomed)|\(gen)|\(info.state == "working" || info.highlightActive ? phase : 0)"
        if !force && sig == _lastRenderedSignature {
            statusLock.unlock()
            return
        }
        _lastRenderedSignature = sig
        statusLock.unlock()

        let shortTarget = info.target.isEmpty ? (info.surface == "web" ? "Chrome" : "macOS") : info.target
        let img = renderMenuBarImage(
            state: info.state,
            shortTarget: shortTarget,
            spinnerPhase: phase,
            appearance: btn.effectiveAppearance
        )
        btn.title = ""
        btn.attributedTitle = NSAttributedString(string: "")
        btn.image = img
        btn.imagePosition = .imageOnly
        btn.setAccessibilityTitle(info.plainTitle)

        if info.state == "stopped" {
            btn.toolTip = "Faster Mac Use (fmu) is STOPPED — Click once to Resume agent automation (Right-click for menu)"
        } else if info.state == "working" {
            btn.toolTip = "Faster Mac Use (fmu) is WORKING on \(shortTarget) (\(info.op)) — Click once to STOP agent immediately (Right-click for menu)"
        } else {
            btn.toolTip = "Faster Mac Use (fmu) is IDLE (not working) — Click for menu"
        }

        positionAndUpdateHudOnMain(info: info, spinnerPhase: phase)
    }

    @objc func handleStatusBarClick(_ sender: Any?) {
        let ev = NSApp.currentEvent
        let isRightClick = (ev?.type == .rightMouseUp)
            || (ev?.modifierFlags.contains(.control) == true)
            || (ev?.modifierFlags.contains(.option) == true)
        if isRightClick {
            showContextMenu()
            return
        }
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        let info = computeDisplayLocked(now: now)
        statusLock.unlock()
        if info.state == "idle" {
            showContextMenu()
            return
        }
        performPrimaryClick()
    }

    func showContextMenuFromHud(event: NSEvent, in view: NSView) {
        let menu = buildContextMenu()
        NSMenu.popUpContextMenu(menu, with: event, for: view)
    }

    private func buildContextMenu() -> NSMenu {
        _ = checkStopped()
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        let info = computeDisplayLocked(now: now)
        let liveViewOn = _liveViewEnabled
        let zoomed = _zoomedPreview
        let hasCustomPos = (_customHudOrigin != nil)
        statusLock.unlock()

        let menu = NSMenu()
        let headerItem = NSMenuItem(title: "Faster Mac Use (fmu)", action: nil, keyEquivalent: "")
        headerItem.isEnabled = false
        menu.addItem(headerItem)

        let stateDesc: String
        let stateColor: NSColor
        if info.stopped {
            stateDesc = "Stopped by User (Agent calls blocked)"
            stateColor = NSColor(calibratedRed: 1.0, green: 0.23, blue: 0.19, alpha: 1.0)
        } else if info.state == "working" {
            let who = sessionDisplayLabel(info.agent)
            stateDesc = "Working — \(who.isEmpty ? "" : "\(who) · ")\(info.surface) (\(info.target.isEmpty ? "active" : info.target) · \(info.op.isEmpty ? "work" : info.op))"
            stateColor = NSColor(calibratedRed: 0.19, green: 0.82, blue: 0.35, alpha: 1.0)
        } else {
            stateDesc = "Idle (Agent is not working right now)"
            stateColor = NSColor(calibratedWhite: 0.55, alpha: 1.0)
        }
        let statusMenuItem = NSMenuItem(title: stateDesc, action: nil, keyEquivalent: "")
        statusMenuItem.image = FMUIcon.statusDotImage(stateColor)
        statusMenuItem.isEnabled = false
        menu.addItem(statusMenuItem)

        if !info.target.isEmpty {
            let lastItem = NSMenuItem(title: "Last Target: \(info.target) (\(info.op.isEmpty ? "snap" : info.op))", action: nil, keyEquivalent: "")
            lastItem.isEnabled = false
            menu.addItem(lastItem)
        }

        func addAction(_ title: String, _ icon: FMUIcon, _ action: Selector) {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
            item.image = icon.menuImage()
            item.target = self
            menu.addItem(item)
        }

        menu.addItem(NSMenuItem.separator())
        if info.stopped {
            addAction("Resume Agent Automation", .play, #selector(menuResumeClicked))
        } else if info.state == "working" {
            addAction("Stop Agent Immediately", .stop, #selector(menuStopClicked))
        }
        addAction("Highlight Target Window on Screen", .target, #selector(menuHighlightClicked))
        let liveItem = NSMenuItem(title: "Show Live View Monitor", action: #selector(menuToggleLiveViewClicked), keyEquivalent: "")
        liveItem.image = FMUIcon.monitor.menuImage()
        liveItem.state = liveViewOn ? .on : .off
        liveItem.target = self
        menu.addItem(liveItem)
        if liveViewOn {
            addAction(zoomed ? "Compact Live Screen Monitor" : "Large HD Live Screen Monitor", zoomed ? .compact : .expand, #selector(menuToggleZoomClicked))
        }
        if liveViewOn && hasCustomPos {
            addAction("Dock Live Monitor to Top-Right", .dock, #selector(menuResetPositionClicked))
        }
        addAction("Reset Agent State", .reset, #selector(menuResetClicked))
        addAction("Permissions & Diagnostics…", .shield, #selector(menuPermissionsClicked))

        menu.addItem(NSMenuItem.separator())
        let sessions = fetchAgentSessions()
        if !sessions.isEmpty {
            let sessHeader = NSMenuItem(title: "Agent Sessions", action: nil, keyEquivalent: "")
            sessHeader.isEnabled = false
            menu.addItem(sessHeader)
            for ses in sessions {
                let tabs = ses["tabs"] as? Int ?? 0
                let idle = ses["idleSec"] as? Int ?? 0
                let item = NSMenuItem(title: "\(ses["label"] as? String ?? "Agent") — \(tabs) tab\(tabs == 1 ? "" : "s")", action: nil, keyEquivalent: "")
                item.image = FMUIcon.statusDotImage(chromeGroupColor(ses["color"] as? String ?? "grey"))
                let sub = NSMenu()
                let idleItem = NSMenuItem(title: idle < 60 ? "Active \(idle)s ago" : "Active \(idle / 60)m ago", action: nil, keyEquivalent: "")
                idleItem.isEnabled = false
                sub.addItem(idleItem)
                let closeItem = NSMenuItem(title: "Close This Session's Agent Tabs", action: #selector(menuCloseSessionTabsClicked(_:)), keyEquivalent: "")
                closeItem.image = FMUIcon.closeTabs.menuImage()
                closeItem.target = self
                closeItem.representedObject = ses["id"] as? String
                sub.addItem(closeItem)
                item.submenu = sub
                menu.addItem(item)
            }
        }
        addAction("Sweep Safe Stale Agent Tabs", .closeTabs, #selector(menuSweepSafeTabsClicked))
        addAction("Reopen Last Closed Agent Tab", .reset, #selector(menuReopenClosedTabClicked))
        addAction("Close All Agent-Opened Chrome Tabs", .closeTabs, #selector(menuCloseAgentTabsClicked))

        menu.addItem(NSMenuItem.separator())
        addAction("Quit fmu Menu Bar & Daemon", .close, #selector(menuQuitClicked))
        return menu
    }

    func menuOutline() -> String {
        func walk(_ menu: NSMenu, depth: Int) -> [String] {
            menu.items.flatMap { item -> [String] in
                if item.isSeparatorItem { return [String(repeating: "  ", count: depth) + "---"] }
                let mark = item.state == .on ? "[x] " : ""
                let flags = (item.image != nil ? " +icon" : "") + (item.isEnabled && item.action != nil ? "" : " (disabled)")
                let line = String(repeating: "  ", count: depth) + mark + item.title + flags
                return [line] + (item.submenu.map { walk($0, depth: depth + 1) } ?? [])
            }
        }
        return walk(buildContextMenu(), depth: 0).joined(separator: "\n")
    }

    func performMenuAction(path: String) -> String {
        let parts = path.components(separatedBy: " > ")
        var menu: NSMenu? = buildContextMenu()
        var found: NSMenuItem?
        for part in parts {
            found = menu?.items.first { $0.title == part || $0.title.hasPrefix(part + " — ") }
            menu = found?.submenu
        }
        guard let item = found, let action = item.action else { return "Error: no actionable menu item at '\(path)'" }
        NSApp.sendAction(action, to: item.target, from: item)
        return "# fmu-menu performed \"\(item.title)\""
    }

    private func showContextMenu() {
        guard let item = statusItem else { return }
        let menu = buildContextMenu()
        item.menu = menu
        item.button?.performClick(nil)
        item.menu = nil
    }

    @objc private func menuStopClicked() {
        triggerStop(reason: "User clicked Stop in macOS menu bar")
    }

    @objc private func menuResumeClicked() {
        triggerResume()
    }

    @objc private func menuHighlightClicked() {
        triggerHighlightWindow()
    }

    @objc private func menuToggleLiveViewClicked() {
        statusLock.lock()
        let enabled = !_liveViewEnabled
        statusLock.unlock()
        setLiveView(enabled)
    }

    @objc private func menuToggleZoomClicked() {
        toggleZoomPreview()
    }

    @objc private func menuResetPositionClicked() {
        resetHudPosition()
    }

    @objc private func menuResetClicked() {
        triggerResume()
        let rtSock = self.runtimeSocketPath
        DispatchQueue.global(qos: .userInteractive).async {
            EngineState.shared.lock.lock()
            EngineState.shared.reset()
            EngineState.shared.lock.unlock()
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"reset\":true,\"resume\":true}")
        }
    }

    @objc private func menuPermissionsClicked() {
        let axOk = AXIsProcessTrusted()
        let srOk = CGPreflightScreenCaptureAccess()
        let alert = NSAlert()
        alert.alertStyle = .informational
        alert.messageText = "Faster Mac Use Permissions & Diagnostics"
        alert.informativeText =
            "Accessibility (native apps): \(axOk ? "Granted" : "Not granted")\n" +
            "Screen Recording (optional OCR & Live View): \(srOk ? "Granted" : "Not granted")\n" +
            "Apple Events (Automation): Not used\n\n" +
            "Run `fmu onboard --web` or `fmu doctor --task all` to inspect or request permissions. " +
            "Web and Chrome tasks require zero macOS privacy permissions."
        alert.addButton(withTitle: "OK")
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }

    private func fetchAgentSessions() -> [[String: Any]] {
        guard let raw = trySendToDaemon(socketPath: runtimeSocketPath, payload: "{\"agentSessions\":{\"format\":\"json\"}}", timeoutSec: 0.35),
              let data = raw.trimmingCharacters(in: .whitespacesAndNewlines).data(using: .utf8),
              let list = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { return [] }
        return list
    }

    @objc private func menuCloseSessionTabsClicked(_ sender: NSMenuItem) {
        guard let owner = sender.representedObject as? String else { return }
        let rtSock = self.runtimeSocketPath
        let payload = String(data: try! JSONSerialization.data(withJSONObject: ["closeAgentTabs": true, "owner": owner, "force": true]), encoding: .utf8)!
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: payload)
        }
    }

    @objc private func menuSweepSafeTabsClicked() {
        let rtSock = self.runtimeSocketPath
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"cleanupTabs\":{\"forceSafeReap\":true}}")
        }
    }

    @objc private func menuReopenClosedTabClicked() {
        let rtSock = self.runtimeSocketPath
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"reopenClosedTab\":true}")
        }
    }

    @objc private func menuCloseAgentTabsClicked() {
        let rtSock = self.runtimeSocketPath
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"closeAgentTabs\":true,\"all\":true,\"force\":true}")
        }
    }

    @objc private func menuQuitClicked() {
        let rtSock = self.runtimeSocketPath
        let axSock = self.daemonSocketPath
        let stopFile = self.stopFilePath
        self.hudPanel?.orderOut(nil)
        self.highlightPanel?.orderOut(nil)
        if let item = self.statusItem {
            NSStatusBar.system.removeStatusItem(item)
            self.statusItem = nil
        }
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"shutdown_daemon\":true}")
            unlink(axSock)
            unlink(stopFile)
            exit(0)
        }
    }
    func dumpUiSnapshots(toDir dirPath: String) -> String {
        if !Thread.isMainThread {
            let waitDeadline = CFAbsoluteTimeGetCurrent() + 0.35
            while CFAbsoluteTimeGetCurrent() < waitDeadline {
                statusLock.lock()
                let busy = _previewCaptureInFlight
                let needsAppFrame = (_surface == "app" && _previewImage == nil)
                statusLock.unlock()
                if !busy && !needsAppFrame {
                    break
                }
                if needsAppFrame && !busy {
                    maybeCaptureWindowThumbnailAsync(force: true)
                }
                Thread.sleep(forTimeInterval: 0.015)
            }
            previewQueue.sync {}
        }
        var saved: [String] = []
        let sem = DispatchSemaphore(value: 0)
        DispatchQueue.main.async { [weak self] in
            defer { sem.signal() }
            guard let self = self else { return }
            self.applyTitleOnMain(force: true)
            try? FileManager.default.createDirectory(atPath: dirPath, withIntermediateDirectories: true)

            func saveViewPng(_ v: NSView, name: String) {
                guard v.bounds.width > 10, v.bounds.height > 10,
                      let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { return }
                v.cacheDisplay(in: v.bounds, to: rep)
                if let png = rep.representation(using: .png, properties: [:]) {
                    let p = (dirPath as NSString).appendingPathComponent(name)
                    try? png.write(to: URL(fileURLWithPath: p))
                    saved.append(p)
                }
            }

            if let hv = self.hudView {
                saveViewPng(hv, name: "hud-\(hv.state).png")
            }
            if let hlv = self.highlightView {
                if hlv.bounds.width < 100 {
                    hlv.frame = NSRect(x: 0, y: 0, width: 244, height: 332)
                }
                saveViewPng(hlv, name: "highlight.png")
            }
            if let btn = self.statusItem?.button {
                saveViewPng(btn, name: "menubar-\(self.hudView?.state ?? "status").png")
            }
        }
        _ = sem.wait(timeout: .now() + 2.0)
        return "# fmu-ui-snapshots count=\(saved.count) files=\(saved.joined(separator: ","))"
    }
}

func interruptibleSleep(ms: Int) -> Bool {
    let totalSec = max(0.0, Double(ms) / 1000.0)
    let deadline = DispatchTime.now().uptimeNanoseconds + UInt64(totalSec * 1_000_000_000.0)
    while DispatchTime.now().uptimeNanoseconds < deadline {
        if MenuBarController.shared.checkStopped() {
            return false
        }
        let now = DispatchTime.now().uptimeNanoseconds
        if now >= deadline { break }
        let remSec = Double(deadline - now) / 1_000_000_000.0
        let sliceSec = min(0.015, remSec)
        if sliceSec > 0 {
            Thread.sleep(forTimeInterval: sliceSec)
        }
    }
    return !MenuBarController.shared.checkStopped()
}

func scrollAXPane(app: TargetApp, root: AXUIElement, point: (x: Int, y: Int), dy: Int) -> (() -> Bool)? {
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(AXUIElementCreateApplication(app.pid), Float(point.x), Float(point.y), &hit) == .success,
          var node = hit else { return nil }
    var window: CFTypeRef?
    guard AXUIElementCopyAttributeValue(node, kAXWindowAttribute as CFString, &window) == .success,
          let window, CFEqual(window, root) else { return nil }
    var child: AXUIElement?
    for _ in 0..<64 {
        if CFEqual(node, root) { break }
        var barRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(node, kAXVerticalScrollBarAttribute as CFString, &barRef) == .success,
           let barRef, CFGetTypeID(barRef) == AXUIElementGetTypeID() {
            let bar = barRef as! AXUIElement
            var sizeRef: CFTypeRef?
            var size = CGSize.zero
            if AXUIElementCopyAttributeValue(node, "AXContentSize" as CFString, &sizeRef) == .success,
               let sizeRef, CFGetTypeID(sizeRef) == AXValueGetTypeID(),
               AXValueGetValue(sizeRef as! AXValue, .cgSize, &size),
               let value = Double(axString(bar, kAXValueAttribute)) {
                let height = readBatchedAttrs(node).h
                if height > 0, size.height > CGFloat(height) {
                    let next = min(1, max(0, value - Double(dy) / (size.height - CGFloat(height))))
                    if AXUIElementSetAttributeValue(bar, kAXValueAttribute as CFString, next as CFNumber) == .success {
                        return {
                            guard let now = Double(axString(bar, kAXValueAttribute)) else { return false }
                            return dy < 0 ? now > value : now < value
                        }
                    }
                }
            }
        }
        // Chromium clips offscreen siblings to zero-size boxes at the pane edge.
        if let child, axString(node, kAXRoleAttribute) == "AXGroup" {
            let rows = axChildren(node)
            if let index = rows.firstIndex(of: child) {
                let pane = readBatchedAttrs(node)
                if let i = clippedRow(from: index, count: rows.count, pane: pane, dy: dy, bounds: { readBatchedAttrs(rows[$0]) }) {
                    let target = rows[i]
                    guard AXUIElementPerformAction(target, "AXScrollToVisible" as CFString) == .success else { return nil }
                    return {
                        let row = readBatchedAttrs(target)
                        return row.w > 0 && row.h > 1 && row.y < pane.y + pane.h && row.y + row.h > pane.y
                    }
                }
            }
        }
        child = node
        var parent: CFTypeRef?
        guard AXUIElementCopyAttributeValue(node, kAXParentAttribute as CFString, &parent) == .success,
              let parent else { break }
        node = parent as! AXUIElement
    }
    return nil
}

func scrollPoint(_ step: StepSpec, frame: CGRect, cursor: VirtualCursorState?) -> (x: Int, y: Int) {
    if let rx = step.rx, let ry = step.ry {
        return resolveRelativePoint(frame: frame, rx: rx, ry: ry)
    }
    if step.x == nil, step.y == nil, let cursor, cursor.lastOp == "move",
       frame.contains(CGPoint(x: cursor.x, y: cursor.y)) {
        return (cursor.x, cursor.y)
    }
    return (step.x ?? Int(frame.midX.rounded()), step.y ?? Int(frame.midY.rounded()))
}

func clippedRow(from index: Int, count: Int, pane: FastAXAttrs, dy: Int, bounds: (Int) -> FastAXAttrs) -> Int? {
    let stride = dy < 0 ? 1 : -1
    var i = index + stride
    while (0..<count).contains(i) {
        let row = bounds(i)
        if row.h <= 1 && (row.w == 0 || row.h == 0) && row.y == (dy < 0 ? pane.y + pane.h : pane.y) {
            return i
        }
        i += stride
    }
    return nil
}

func settleAndWalkAXTree(
    root: AXUIElement,
    winKey: String,
    pid: pid_t,
    cachedNodes: [NodeRecord],
    cachedElements: [AXUIElement],
    prevCrc: String,
    query: String?,
    shouldSettle: Bool,
    skipWebArea: Bool = false,
    persistState: Bool = true
) -> (nodes: [NodeRecord], elements: [AXUIElement], crc: String, prunedWebArea: Bool) {
    let state = EngineState.shared
    if shouldSettle {
        if !interruptibleSleep(ms: 10) {
            return (cachedNodes, cachedElements, prevCrc, persistState && state.prunedWebAreaWindows.contains(winKey))
        }
    }
    var walked = walkAXTree(root, winKey: winKey, query: query, skipWebArea: skipWebArea, persistPrunedState: persistState)
    var curCrc = crc32(walked.nodes.map { $0.compactLine }.joined(separator: "\n"))
    if shouldSettle {
        for _ in 0..<2 where curCrc == prevCrc {
            if !interruptibleSleep(ms: 15) { break }
            walked = walkAXTree(root, winKey: winKey, query: query, skipWebArea: skipWebArea, persistPrunedState: persistState)
            curCrc = crc32(walked.nodes.map { $0.compactLine }.joined(separator: "\n"))
        }
    }
    _ = state.consumeDirtyState(pid)
    if persistState {
        state.windowSyncedSeq[winKey] = state.currentPidSeq(pid)
    }
    return (walked.nodes, walked.elements, curCrc, walked.prunedWebArea)
}

func handleControlRequest(_ req: BatchRequest) -> String? {
    if let upd = req.statusUpdate {
        let st = (upd.state ?? "").lowercased()
        if st == "working" {
            MenuBarController.shared.beginWork(
                surface: upd.surface ?? "web",
                target: upd.target ?? "Chrome",
                op: upd.op ?? "work",
                stepCount: upd.stepCount ?? 1,
                agent: upd.agent ?? req.effectiveAgent,
                cursorX: upd.cursorX,
                cursorY: upd.cursorY,
                cursorLabel: upd.cursorLabel,
                winW: upd.winW,
                winH: upd.winH,
                previewPath: upd.previewPath,
                previewNodes: upd.previewNodes,
                isHeadless: upd.isHeadless
            )
        } else if st == "frame" {
            MenuBarController.shared.pushLiveFrame(
                surface: upd.surface ?? "web",
                target: upd.target ?? "",
                op: upd.op ?? "",
                cursorX: upd.cursorX,
                cursorY: upd.cursorY,
                cursorLabel: upd.cursorLabel,
                winW: upd.winW,
                winH: upd.winH,
                previewPath: upd.previewPath,
                isHeadless: upd.isHeadless
            )
        } else if st == "done" || st == "idle" {
            MenuBarController.shared.endWork(
                surface: upd.surface ?? "web",
                target: upd.target ?? "",
                op: upd.op ?? "",
                stepCount: upd.stepCount,
                forceIdle: st == "idle",
                cursorX: upd.cursorX,
                cursorY: upd.cursorY,
                cursorLabel: upd.cursorLabel,
                winW: upd.winW,
                winH: upd.winH,
                previewPath: upd.previewPath,
                previewNodes: upd.previewNodes,
                isHeadless: upd.isHeadless
            )
        }
        return MenuBarController.shared.statusLine()
    }

    if let snapDir = req.dumpUiSnapshots, !snapDir.isEmpty {
        return MenuBarController.shared.dumpUiSnapshots(toDir: snapDir)
    }

    if req.highlightWindow == true {
        MenuBarController.shared.triggerHighlightWindow()
        return MenuBarController.shared.statusLine()
    }

    if req.menuOutline == true {
        return DispatchQueue.main.sync { MenuBarController.shared.menuOutline() }
    }

    if let path = req.menuAction {
        return DispatchQueue.main.sync { MenuBarController.shared.performMenuAction(path: path) }
    }

    if let enabled = req.liveView {
        MenuBarController.shared.setLiveView(enabled)
        return MenuBarController.shared.statusLine()
    }

    if req.togglePreview == true {
        MenuBarController.shared.toggleLivePreview()
        return MenuBarController.shared.statusLine()
    }

    if req.toggleZoom == true {
        MenuBarController.shared.toggleZoomPreview()
        return MenuBarController.shared.statusLine()
    }

    if req.clickStatusBar == true {
        MenuBarController.shared.performPrimaryClick()
        return MenuBarController.shared.statusLine()
    }

    if req.stop == true {
        MenuBarController.shared.triggerStop(reason: "User stopped fmu")
        return MenuBarController.shared.statusLine()
    }

    if req.resume == true {
        MenuBarController.shared.triggerResume()
        if req.reset != true && (req.app ?? "").isEmpty {
            return MenuBarController.shared.statusLine()
        }
    }

    if req.requestAccessibility == true {
        if AXIsProcessTrusted() {
            return "# fmu-ax accessibility trusted=true requested=false"
        }
        let request: () -> Bool = {
            let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            return AXIsProcessTrustedWithOptions(options)
        }
        let trustedNow = Thread.isMainThread ? request() : DispatchQueue.main.sync(execute: request)
        return "# fmu-ax accessibility trusted=\(trustedNow ? "true" : "false") requested=true"
    }

    if req.requestScreenCapture == true {
        if CGPreflightScreenCaptureAccess() {
            return "# fmu-ax screenCapture granted=true requested=false"
        }
        let request: () -> Bool = {
            return CGRequestScreenCaptureAccess()
        }
        let grantedNow = Thread.isMainThread ? request() : DispatchQueue.main.sync(execute: request)
        return "# fmu-ax screenCapture granted=\(grantedNow ? "true" : "false") requested=true"
    }

    if req.statusBar == true {
        return MenuBarController.shared.statusLine()
    }

    if MenuBarController.shared.checkStopped() {
        return userStoppedErrorMessage
    }

    if let imgPath = req.imagePath, !imgPath.isEmpty {
        return performImageFileOCR(
            imagePath: imgPath,
            clipX: req.clipX ?? 0.0,
            clipY: req.clipY ?? 0.0,
            clipW: req.clipW ?? 0.0,
            clipH: req.clipH ?? 0.0
        )
    }
    return nil
}

func executeRequest(_ req: BatchRequest) -> String {
    let t0 = DispatchTime.now().uptimeNanoseconds
    if let ctrl = handleControlRequest(req) {
        return ctrl
    }

    let state = EngineState.shared
    state.lock.lock()
    defer { state.lock.unlock() }

    if req.getCursors == true {
        let sorted = state.agentCursors.values.sorted { $0.agent < $1.agent }
        var lines = ["# ax-cursors count=\(sorted.count)"]
        for c in sorted {
            lines.append("@cursor agent=\"\(c.agent)\" surface=app app=\"\(c.app)\" uid=\(c.uid) pos=(\(c.x),\(c.y)) op=\(c.lastOp)")
        }
        return lines.joined(separator: "\n")
    }

    if req.reset == true {
        let explicitAgent = req.agent ?? req.cursor
        state.reset(agent: explicitAgent)
        if let ag = explicitAgent, !ag.isEmpty {
            return "# fmu-ax state reset agent=\(ag)"
        }
        MenuBarController.shared.endWork(surface: "idle", target: "", op: "", forceIdle: true)
        return "# fmu-ax state reset"
    }
    guard let appName = req.app, !appName.isEmpty else {
        return "Error: missing `app` parameter"
    }
    if !AXIsProcessTrusted() {
        return "Error: macOS Accessibility permission not granted (AXIsProcessTrusted=false) for fmu-ax (pid=\(getpid())); run `fmu doctor --fix` or check System Settings > Privacy & Security > Accessibility (or System & App Protection Overrides if macOS routes there) and allow the app macOS identifies (possibly your terminal or IDE) only if trusted"
    }
    guard var app = findApp(nameOrBundle: appName) else {
        return "Error: app not found (\(appName))"
    }

    let agentId = req.effectiveAgent
    let firstOp = req.steps?.first?.effectiveOp ?? (req.diff == true ? "diff" : "snap")
    var lastExecutedOp = firstOp
    let totalSteps = req.steps?.count ?? 0
    MenuBarController.shared.beginWork(
        surface: "app",
        target: app.name,
        op: firstOp,
        stepCount: max(1, totalSteps),
        agent: req.agentLabel ?? agentId
    )
    defer {
        MenuBarController.shared.endWork(surface: "app", target: app.name, op: lastExecutedOp, stepCount: max(1, totalSteps))
    }
    let hasQuery = !(req.query ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    let root: AXUIElement
    let winTitle: String
    switch resolveTargetWindow(
        app,
        windowFilter: req.effectiveWindowFilter,
        windowIndex: req.effectiveWindowIndex,
        urlFilter: req.effectiveUrlFilter
    ) {
    case .notFound(let errMsg):
        return errMsg
    case .matched(let r, let wt):
        root = r
        winTitle = wt
    }
    _ = _AXUIElementGetWindow(root, &app.windowID)

    let rootIsMain = isWindowMain(app.pid, root)
    let continuityMode = isContinuityStreamApp(app)
    let skipWebArea = isDedicatedWebBrowserApp(app) && req.fullPage != true && req.includeWebArea != true
    let hasKnownWindowID = (app.windowID != kCGNullWindowID)
    let canPersistWindowState = hasKnownWindowID || continuityMode
    let hasExplicitWindowSelector = (req.effectiveWindowFilter != nil || req.effectiveWindowIndex != nil || req.effectiveUrlFilter != nil)
    let requireExactCapture = hasKnownWindowID || hasExplicitWindowSelector
    let appNameKey = app.name.lowercased()
    let winKey = makeWindowIdentityKey(
        appName: app.name,
        pid: app.pid,
        windowID: app.windowID,
        winTitle: winTitle,
        skipWebArea: skipWebArea
    )
    let baselineKey = "\(agentId)|\(winKey)"
    let stateWinKey: String? = canPersistWindowState ? winKey : nil
    let stateBaselineKey: String? = canPersistWindowState ? baselineKey : nil
    let pidChanged = (state.appPidByKey[appNameKey] != nil && state.appPidByKey[appNameKey] != app.pid)
    if let oldPid = state.appPidByKey[appNameKey], pidChanged {
        state.purgeAppPid(oldPid, appNameLower: appNameKey)
    }
    state.appPidByKey[appNameKey] = app.pid
    let hadBaseline = canPersistWindowState && (state.windowBaselines[baselineKey] != nil)
    let stepsList = req.steps ?? []
    let hasSteps = !stepsList.isEmpty
    let isPureScreenshotOnly = hasSteps
        && !hasQuery
        && req.ocr != true
        && req.diff != false
        && stepsList.contains(where: { $0.effectiveOp == "screenshot" })
        && stepsList.allSatisfy({ let op = $0.effectiveOp; return op == "screenshot" || op == "wait" || op == "sleep" || op == "settle" })
    if hasSteps && !isPureScreenshotOnly {
        let initAttrs = readBatchedAttrs(root)
        let initBounds = CGRect(
            x: initAttrs.x,
            y: initAttrs.y,
            width: max(200, initAttrs.w),
            height: max(140, initAttrs.h)
        )
        MenuBarController.shared.updateAppWindowPreview(
            pid: app.pid,
            windowID: app.windowID,
            appName: app.name,
            winTitle: winTitle,
            winRect: initBounds,
            nodes: [],
            cursor: state.agentCursors[agentId],
            forceCapture: true
        )
    }

    var currentNodes: [NodeRecord]
    var currentElements: [AXUIElement]
    var currentPrunedWebArea = canPersistWindowState && state.prunedWebAreaWindows.contains(winKey)
    func runWalkAX() {
        let walked = walkAXTree(
            root,
            winKey: winKey,
            query: req.query,
            skipWebArea: skipWebArea,
            persistPrunedState: canPersistWindowState
        )
        currentNodes = walked.nodes
        currentElements = walked.elements
        currentPrunedWebArea = walked.prunedWebArea
    }
    if isPureScreenshotOnly {
        currentNodes = []
        currentElements = []
    } else if canPersistWindowState && !pidChanged && !hasQuery && (hasSteps || req.diff != false),
       let cachedNodes = state.latestWindowNodes[winKey] ?? state.windowBaselines[baselineKey],
       !cachedNodes.isEmpty {
        let cachedEls = state.latestWindowElements[winKey] ?? cachedNodes.compactMap { state.uidToElement[$0.uid] }
        if cachedEls.count == cachedNodes.count {
            if hasSteps {
                currentNodes = cachedNodes
                currentElements = cachedEls
            } else {
                let curSeq = state.currentPidSeq(app.pid)
                let syncedSeq = state.windowSyncedSeq[winKey]
                if !state.isStructurallyDirty(app.pid) && syncedSeq == curSeq {
                    currentNodes = cachedNodes
                    currentElements = cachedEls
                } else {
                    let dirtyInfo = state.consumeDirtyState(app.pid)
                    if !dirtyInfo.structural,
                       let refreshed = refreshDirtyLeavesInPlace(
                           nodes: cachedNodes,
                           elements: cachedEls,
                           dirtyHashes: dirtyInfo.hashes,
                           refreshValueBearers: true
                       ) {
                        currentNodes = refreshed
                        currentElements = cachedEls
                        state.windowSyncedSeq[winKey] = dirtyInfo.seq
                    } else {
                        currentNodes = []
                        currentElements = []
                        runWalkAX()
                        _ = state.consumeDirtyState(app.pid)
                        state.windowSyncedSeq[winKey] = state.currentPidSeq(app.pid)
                    }
                }
            }
        } else {
            currentNodes = []
            currentElements = []
            runWalkAX()
            _ = state.consumeDirtyState(app.pid)
            state.windowSyncedSeq[winKey] = state.currentPidSeq(app.pid)
        }
    } else {
        currentNodes = []
        currentElements = []
        runWalkAX()
        if canPersistWindowState && !hasQuery {
            _ = state.consumeDirtyState(app.pid)
            state.windowSyncedSeq[winKey] = state.currentPidSeq(app.pid)
        }
    }
    if !hasQuery && !isPureScreenshotOnly
        && state.lazyAxAcceptedPids.contains(app.pid)
        && !state.postWakeRewalkedPids.contains(app.pid),
       let wokeAt = state.wokenAtNanos[app.pid],
       (DispatchTime.now().uptimeNanoseconds - wokeAt) < 150_000_000 {
        let probeAttrs = readBatchedAttrs(root)
        let probeFrame = (probeAttrs.w > 40 && probeAttrs.h > 40)
            ? CGRect(x: probeAttrs.x, y: probeAttrs.y, width: probeAttrs.w, height: probeAttrs.h)
            : (quartzWindowInfo(pid: app.pid, windowID: app.windowID).bounds ?? CGRect.zero)
        let probeCoverage = classifyAXSurface(
            nodes: currentNodes,
            winFrame: probeFrame,
            winTitle: winTitle,
            axTrusted: true,
            prunedBrowserWebArea: skipWebArea && currentPrunedWebArea,
            continuityMode: continuityMode
        )
        if case .axBlind = probeCoverage {
            state.postWakeRewalkedPids.insert(app.pid)
            let seqBefore = state.currentPidSeq(app.pid)
            for _ in 0..<4 {
                if !interruptibleSleep(ms: 10) {
                    return userStoppedErrorMessage
                }
                if state.currentPidSeq(app.pid) != seqBefore {
                    break
                }
            }
            runWalkAX()
            if canPersistWindowState {
                _ = state.consumeDirtyState(app.pid)
                state.windowSyncedSeq[winKey] = state.currentPidSeq(app.pid)
            }
        }
    }
    if canPersistWindowState && !hasQuery && !currentNodes.isEmpty {
        state.latestWindowNodes[winKey] = currentNodes
        state.latestWindowElements[winKey] = currentElements
    }

    if canPersistWindowState && !hadBaseline && !hasQuery && !currentNodes.isEmpty {
        state.windowBaselines[baselineKey] = currentNodes
        state.windowCrc[baselineKey] = crc32(currentNodes.map { $0.compactLine }.joined(separator: "\n"))
    }
    let prevNodes = canPersistWindowState ? (state.windowBaselines[baselineKey] ?? []) : []
    let prevCrc = canPersistWindowState ? (state.windowCrc[baselineKey] ?? "") : ""

    var stepErrors: [String] = []
    var ocrOutput: [String] = []
    var latestLiveOCRTexts: [String] = []
    var cachedCapture: WindowCapture? = nil
    var scrollProbe: (point: (x: Int, y: Int), moved: (() -> Bool)?)?
    var didMutate = false
    var didWait = false
    var blindSpotAttempted = false
    var blindSpotFailed = false
    var batchRecoveredViaBlindClick = false
    var probedScreenRecording: Bool? = nil
    var continuityDisconnectedReason: String? = nil
    func liveWindowFrame() -> CGRect {
        let attrs = readBatchedAttrs(root)
        if attrs.w > 40 && attrs.h > 40 {
            return CGRect(x: attrs.x, y: attrs.y, width: attrs.w, height: attrs.h)
        }
        if let qb = quartzWindowInfo(pid: app.pid, windowID: app.windowID).bounds, qb.width > 40, qb.height > 40 {
            return qb
        }
        return CGRect.zero
    }
    func liveWindowIdentity() -> (windowID: CGWindowID, title: String, frame: CGRect, alive: Bool) {
        let alive = isProcessAndAXAlive(app.pid)
        var wid: CGWindowID = kCGNullWindowID
        let gotWid = (_AXUIElementGetWindow(root, &wid) == .success)
        let title = axString(root, kAXTitleAttribute)
        let attrs = readBatchedAttrs(root)
        let frame: CGRect
        if attrs.w > 40 && attrs.h > 40 {
            frame = CGRect(x: attrs.x, y: attrs.y, width: attrs.w, height: attrs.h)
        } else if gotWid && wid != kCGNullWindowID,
                  let qb = quartzWindowInfo(pid: app.pid, windowID: wid).bounds,
                  qb.width > 40 && qb.height > 40 {
            frame = qb
        } else {
            frame = CGRect.zero
        }
        return (gotWid ? wid : kCGNullWindowID, title, frame, alive)
    }
    func currentWindowFrame() -> CGRect {
        let live = liveWindowFrame()
        if live.width > 40 && live.height > 40 {
            return live
        }
        if canPersistWindowState, let f = state.lastReportedWinFrame[winKey], f.width > 40, f.height > 40 {
            return f
        }
        let attrs = readBatchedAttrs(root)
        return CGRect(x: attrs.x, y: attrs.y, width: max(100, attrs.w), height: max(100, attrs.h))
    }
    func recordAgentCursor(uid: String, label: String, x: Int, y: Int, lastOp: String) {
        state.agentCursors[agentId] = VirtualCursorState(
            agent: agentId,
            app: app.name,
            window: winTitle,
            uid: uid,
            label: label,
            x: x,
            y: y,
            lastOp: lastOp
        )
        state.agentCursorWinKey[agentId] = winKey
    }
    if continuityMode && hasSteps && !hasQuery && req.ocr != false {
        // A status probe must not reassign an explicit @oN to a new capture.
        let probeWinKey = stepsList.contains { $0.effectiveUid?.hasPrefix("@o") == true } ? nil : stateWinKey
        func isContinuityReconnectStep(_ s: StepSpec) -> Bool {
            guard s.effectiveOp == "click" else { return false }
            if s.explicitUidTarget == nil, let nm = s.effectiveName?.lowercased(),
               continuityOverlayActionLabels.contains(nm) {
                return true
            }
            if let uid = s.effectiveUid {
                if let n = currentNodes.first(where: { $0.uid == uid }),
                   continuityOverlayActionLabels.contains(n.label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) {
                    return true
                }
                if canPersistWindowState,
                   let o = (state.latestOCRRecords[winKey] ?? []).first(where: { $0.uid == uid }),
                   continuityOverlayActionLabels.contains(o.label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) {
                    return true
                }
            }
            return false
        }
        let hasMutatingStep = (req.steps ?? []).contains { s in
            let sop = s.effectiveOp
            return sop != "ocr" && sop != "screenshot" && sop != "wait" && sop != "settle" && sop != "snapshot" && sop != "diff"
                && !isContinuityReconnectStep(s)
        }
        if currentNodes.contains(where: isContinuityStatusOverlayNode) {
            if MenuBarController.shared.checkStopped() {
                return userStoppedErrorMessage
            }
            let preOCR = performWindowOCRDetailed(app: app, winKey: probeWinKey, winTitle: winTitle, fallbackNodes: currentNodes, baselineKey: stateBaselineKey, requireExactWindow: requireExactCapture)
            if MenuBarController.shared.checkStopped() {
                return userStoppedErrorMessage
            }
            let preOCRTexts = preOCR.liveTexts
            if let reason = preOCR.disconnectReason, hasMutatingStep {
                continuityDisconnectedReason = reason
                ocrOutput.append(contentsOf: preOCR.lines)
            } else if !preOCRTexts.isEmpty {
                (currentNodes, currentElements) = filterStaleContinuityOverlayNodes(
                    nodes: currentNodes,
                    elements: currentElements,
                    ocrTexts: preOCRTexts
                )
                latestLiveOCRTexts = preOCRTexts
            }
        } else if hasMutatingStep,
                  canPersistWindowState,
                  let prevTexts = state.latestOCRRecords[winKey]?.map({ $0.label }),
                  continuityOverlayStatusReason(from: prevTexts) != nil {
            if MenuBarController.shared.checkStopped() {
                return userStoppedErrorMessage
            }
            let preOCR = performWindowOCRDetailed(app: app, winKey: probeWinKey, winTitle: winTitle, fallbackNodes: currentNodes, baselineKey: stateBaselineKey, requireExactWindow: requireExactCapture)
            if MenuBarController.shared.checkStopped() {
                return userStoppedErrorMessage
            }
            if let reason = preOCR.disconnectReason {
                continuityDisconnectedReason = reason
                ocrOutput.append(contentsOf: preOCR.lines)
            } else if !preOCR.liveTexts.isEmpty {
                latestLiveOCRTexts = preOCR.liveTexts
            }
        }
    }
    if let reason = continuityDisconnectedReason {
        stepErrors.append("Continuity disconnected: \"\(reason)\" — lock the iPhone to reconnect")
    } else if let steps = req.steps, !steps.isEmpty {
        let initRootAttrs = readBatchedAttrs(root)
        let repOrig: (x: Int, y: Int)
        if canPersistWindowState, let cached = state.lastReportedWinOrigin[winKey] {
            repOrig = cached
        } else if continuityMode, let lb = quartzWindowInfo(pid: app.pid, windowID: app.windowID).bounds, lb.width > 40 {
            repOrig = (x: Int(lb.origin.x), y: Int(lb.origin.y))
        } else {
            repOrig = (x: initRootAttrs.x, y: initRootAttrs.y)
        }
        let hidSession = ContinuityHIDSession(app: app, rootWin: root, reportedOrigin: repOrig)
        defer {
            hidSession.restore()
        }
        for (i, step) in steps.enumerated() {
            if MenuBarController.shared.checkStopped() {
                return userStoppedErrorMessage
            }
            let op = step.effectiveOp
            if op.isEmpty {
                stepErrors.append("step \(i+1): missing 'op' (or 'action') field in step; supported ops: click, longPress, set, move, type, key, scroll, drag, swipe, menu, wait, settle, ocr, screenshot")
                continue
            }
            lastExecutedOp = op
            MenuBarController.shared.updateWorkOp(op)
            var stepDispatchedMutation = false
            defer {
                if stepDispatchedMutation {
                    didMutate = true
                    cachedCapture = nil
                    if canPersistWindowState {
                        state.latestOCRMeta[winKey]?.mutatedSinceCapture = true
                    }
                    blindSpotFailed = false
                }
                if (stepDispatchedMutation || op == "move") && (op == "click" || op == "longPress" || op == "set" || op == "move" || op == "type" || op == "key" || op == "menu") {
                    MenuBarController.shared.updateAppCursorOnly(cursor: state.agentCursors[agentId], op: op)
                }
            }
            if op == "upload" {
                stepErrors.append("step \(i+1): op 'upload' is only supported on surface=\"web\" via the MV3 extension CDP bridge (DOM.setFileInputFiles)")
                continue
            }
            switch op {
            case "snapshot", "diff":
                break
            case "wait":
                didWait = true
                cachedCapture = nil
                if !interruptibleSleep(ms: step.ms ?? 30) {
                    return userStoppedErrorMessage
                }
            case "settle":
                didWait = true
                cachedCapture = nil
                if !interruptibleSleep(ms: 10) {
                    return userStoppedErrorMessage
                }
            case "ocr":
                if MenuBarController.shared.checkStopped() {
                    return userStoppedErrorMessage
                }
                probedScreenRecording = CGPreflightScreenCaptureAccess()
                let ocrStepRes = performWindowOCRDetailed(
                    app: app,
                    winKey: stateWinKey,
                    winTitle: winTitle,
                    fallbackNodes: currentNodes,
                    baselineKey: stateBaselineKey,
                    preCaptured: cachedCapture,
                    requireExactWindow: requireExactCapture
                )
                if MenuBarController.shared.checkStopped() {
                    return userStoppedErrorMessage
                }
                if let cap = ocrStepRes.captured {
                    cachedCapture = cap
                }
                ocrOutput.append(contentsOf: ocrStepRes.lines)
                latestLiveOCRTexts = ocrStepRes.liveTexts
                if let reason = ocrStepRes.disconnectReason {
                    continuityDisconnectedReason = reason
                }
            case "scroll":
                let frame = continuityMode ? currentWindowFrame() : CGRect(
                    x: initRootAttrs.x, y: initRootAttrs.y, width: initRootAttrs.w, height: initRootAttrs.h
                )
                let cursor = state.agentCursors[agentId]
                let sameWindow = (state.agentCursorWinKey[agentId] == winKey)
                let resolvedPt = scrollPoint(step, frame: frame, cursor: sameWindow ? cursor : nil)
                let dir = (step.direction ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                var dx = step.dx ?? 0
                var dy = step.dy ?? (dir.isEmpty ? -320 : 0)
                switch dir {
                case "down":
                    dy = -abs(step.dy ?? 640)
                case "up":
                    dy = abs(step.dy ?? 640)
                case "left":
                    dx = abs(step.dx ?? 420)
                case "right":
                    dx = -abs(step.dx ?? 420)
                default:
                    break
                }
                let repeatCount = max(1, min(8, step.count ?? 1))
                for rep in 0..<repeatCount {
                    if MenuBarController.shared.checkStopped() {
                        return userStoppedErrorMessage
                    }
                    if continuityMode {
                        hidSession.scroll(x: resolvedPt.x, y: resolvedPt.y, dx: dx, dy: dy)
                        stepDispatchedMutation = true
                    } else {
                        let moved = dx == 0 && dy != 0 ? scrollAXPane(app: app, root: root, point: resolvedPt, dy: dy) : nil
                        scrollProbe = (resolvedPt, moved)
                        if moved != nil {
                            stepDispatchedMutation = true
                        } else if let ev = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: Int32(dy), wheel2: Int32(dx), wheel3: 0) {
                            ev.location = CGPoint(x: resolvedPt.x, y: resolvedPt.y)
                            ev.postToPid(app.pid)
                            stepDispatchedMutation = true
                        }
                    }
                    if rep + 1 < repeatCount {
                        if !interruptibleSleep(ms: 120) {
                            return userStoppedErrorMessage
                        }
                    }
                }
            case "drag":
                let frame = currentWindowFrame()
                let fx: Int
                let fy: Int
                let tx: Int
                let ty: Int
                if let dir = step.direction, let pts = computeSwipeEndpoints(frame: frame, direction: dir, distance: step.distance) {
                    fx = pts.fromX
                    fy = pts.fromY
                    tx = pts.toX
                    ty = pts.toY
                } else if let rx = step.rx, let ry = step.ry, let trx = step.toRx, let try_ = step.toRy {
                    let sPt = resolveRelativePoint(frame: frame, rx: rx, ry: ry)
                    let ePt = resolveRelativePoint(frame: frame, rx: trx, ry: try_)
                    fx = sPt.x; fy = sPt.y; tx = ePt.x; ty = ePt.y
                } else {
                    fx = step.x ?? Int((frame.origin.x + frame.width * 0.5).rounded())
                    fy = step.y ?? Int((frame.origin.y + frame.height * 0.72).rounded())
                    tx = step.toX ?? fx
                    ty = step.toY ?? Int((frame.origin.y + frame.height * 0.28).rounded())
                }
                let dur = step.effectiveDurationMs ?? 220
                let repeatCount = max(1, min(8, step.count ?? 1))
                for rep in 0..<repeatCount {
                    if MenuBarController.shared.checkStopped() {
                        return userStoppedErrorMessage
                    }
                    hidSession.drag(fromX: fx, fromY: fy, toX: tx, toY: ty, durationMs: dur)
                    stepDispatchedMutation = true
                    if rep + 1 < repeatCount {
                        if !interruptibleSleep(ms: 180) {
                            return userStoppedErrorMessage
                        }
                    }
                }
            case "screenshot":
                if didMutate && cachedCapture == nil {
                    if !interruptibleSleep(ms: 25) {
                        return userStoppedErrorMessage
                    }
                }
                if MenuBarController.shared.checkStopped() {
                    return userStoppedErrorMessage
                }
                let rawShotPath = step.value ?? step.target ?? step.files?.first
                let shotRes = saveAppWindowScreenshot(
                    app: app,
                    requestedPath: rawShotPath,
                    preCaptured: cachedCapture,
                    requireExactWindow: requireExactCapture
                )
                if MenuBarController.shared.checkStopped() {
                    return userStoppedErrorMessage
                }
                if let cap = shotRes.captured {
                    cachedCapture = cap
                }
                if let savedPath = shotRes.path {
                    ocrOutput.append("# screenshot path=\"\(savedPath)\" size=\(shotRes.w)x\(shotRes.h)")
                } else if let errMsg = shotRes.error, !(step.optional ?? false) {
                    stepErrors.append("step \(i+1) (screenshot): \(errMsg)")
                }
            case "key":
                guard let chord = step.effectiveKey else {
                    if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1): key op requires 'key' (or 'name'/'value') parameter")
                    }
                    continue
                }
                if MenuBarController.shared.checkStopped() {
                    return userStoppedErrorMessage
                }
                let lc = chord.lowercased()
                var handledViaAX = false
                if lc == "escape" || lc == "esc" || lc == "clear" {
                    if let clrIdx = currentNodes.firstIndex(where: {
                        $0.role == "button" && ($0.label.lowercased() == "clear" || $0.label.lowercased() == "all clear")
                    }), clrIdx < currentElements.count {
                        if AXUIElementPerformAction(currentElements[clrIdx], kAXPressAction as CFString) == .success {
                            let cNode = currentNodes[clrIdx]
                            recordAgentCursor(
                                uid: cNode.uid,
                                label: cNode.label,
                                x: cNode.x + cNode.w / 2,
                                y: cNode.y + cNode.h / 2,
                                lastOp: "key"
                            )
                            handledViaAX = true
                            stepDispatchedMutation = true
                        }
                    }
                    if !handledViaAX {
                        var cancelRef: CFTypeRef?
                        if AXUIElementCopyAttributeValue(root, kAXCancelButtonAttribute as CFString, &cancelRef) == .success,
                           let cancelBtn = cancelRef,
                           AXUIElementPerformAction(cancelBtn as! AXUIElement, kAXPressAction as CFString) == .success {
                            handledViaAX = true
                            stepDispatchedMutation = true
                        } else if detectDisabledNSOpenPanel(nodes: currentNodes) != nil,
                                  let cancelIdx = currentNodes.firstIndex(where: {
                                      $0.role == "button" && ["cancel", "取消"].contains($0.label.lowercased())
                                  }), cancelIdx < currentElements.count {
                            if AXUIElementPerformAction(currentElements[cancelIdx], kAXPressAction as CFString) == .success {
                                handledViaAX = true
                                stepDispatchedMutation = true
                            }
                        }
                    }
                } else if !rootIsMain && (lc == "return" || lc == "enter") {
                    var defRef: CFTypeRef?
                    if AXUIElementCopyAttributeValue(root, kAXDefaultButtonAttribute as CFString, &defRef) == .success,
                       let defBtn = defRef,
                       AXUIElementPerformAction(defBtn as! AXUIElement, kAXPressAction as CFString) == .success {
                        handledViaAX = true
                        stepDispatchedMutation = true
                    }
                }
                if !handledViaAX {
                    if continuityMode {
                        if let navPath = continuityNavigationMenuPath(for: chord),
                           invokeMenuBar(app.pid, path: navPath) {
                            handledViaAX = true
                            stepDispatchedMutation = true
                        } else {
                            hidSession.keyChord(chord)
                            stepDispatchedMutation = true
                        }
                    } else if rootIsMain {
                        postKeyChordToPid(app.pid, chord: chord)
                        stepDispatchedMutation = true
                        if !interruptibleSleep(ms: 12) {
                            return userStoppedErrorMessage
                        }
                    } else if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1): key '\(chord)' refused on non-main window \"\(winTitle)\" because CGEvent.postToPid routes keys to the app's AXMainWindow; use AX click/set or surface=\"web\" MV3 extension bridge")
                    }
                }
            case "type":
                guard let text = step.effectiveValue ?? step.effectiveName else {
                    if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1): type op requires 'value' (or 'text'/'name') parameter")
                    }
                    continue
                }
                if MenuBarController.shared.checkStopped() {
                    return userStoppedErrorMessage
                }
                if continuityMode {
                    hidSession.typeText(text)
                    stepDispatchedMutation = true
                } else if rootIsMain {
                    postBatchedUnicodeTextToPid(app.pid, text: text)
                    stepDispatchedMutation = true
                } else {
                    var insertedViaAX = false
                    if let cur = state.agentCursors[agentId],
                       state.agentCursorWinKey[agentId] == winKey,
                       let focEl = state.uidToElement[cur.uid] {
                        if AXUIElementSetAttributeValue(focEl, kAXSelectedTextAttribute as CFString, text as CFTypeRef) == .success {
                            insertedViaAX = true
                            stepDispatchedMutation = true
                        }
                    }
                    if !insertedViaAX && !(step.optional ?? false) {
                        stepErrors.append("step \(i+1): type refused on non-main window \"\(winTitle)\" because CGEvent.postToPid routes keys to the app's AXMainWindow; use op=\"set\" on a target uid or surface=\"web\" MV3 extension bridge")
                    }
                }
            case "menu":
                guard let p = step.effectiveMenuPath, !p.isEmpty else {
                    if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1): menu op requires non-empty 'path' array")
                    }
                    continue
                }
                if MenuBarController.shared.checkStopped() {
                    return userStoppedErrorMessage
                }
                if invokeMenuBar(app.pid, path: p) {
                    stepDispatchedMutation = true
                } else if !(step.optional ?? false) {
                    stepErrors.append("step \(i+1): menu not found")
                }
            case "click", "longPress", "set", "move":
                let stepHasExplicitUid = step.explicitUidTarget != nil
                let coordPoint: (x: Int, y: Int)?
                if let rx = step.rx, let ry = step.ry {
                    coordPoint = resolveRelativePoint(frame: currentWindowFrame(), rx: rx, ry: ry)
                } else if let cx = step.x, let cy = step.y {
                    coordPoint = (cx, cy)
                } else {
                    coordPoint = nil
                }
                if !stepHasExplicitUid, let pt = coordPoint, (op == "click" || op == "longPress" || op == "move") {
                    if MenuBarController.shared.checkStopped() {
                        return userStoppedErrorMessage
                    }
                    let cx = pt.x
                    let cy = pt.y
                    let hitIdx = currentNodes.firstIndex(where: { n in
                        n.w > 0 && n.h > 0 && cx >= n.x && cx <= (n.x + n.w) && cy >= n.y && cy <= (n.y + n.h)
                    })
                    let hitNode = hitIdx != nil ? currentNodes[hitIdx!] : nil
                    recordAgentCursor(
                        uid: hitNode?.uid ?? "@xy",
                        label: hitNode?.label ?? "",
                        x: cx,
                        y: cy,
                        lastOp: op
                    )
                    if op == "move" {
                        continue
                    }
                    if op == "longPress" {
                        hidSession.longPress(x: cx, y: cy, durationMs: step.effectiveDurationMs ?? 650)
                        stepDispatchedMutation = true
                        continue
                    }
                    var clickedViaAX = false
                    if !continuityMode {
                        if let hIdx = hitIdx, hIdx < currentElements.count {
                            let hitEl = currentElements[hIdx]
                            if AXUIElementPerformAction(hitEl, kAXPressAction as CFString) == .success
                                || AXUIElementPerformAction(hitEl, kAXConfirmAction as CFString) == .success {
                                clickedViaAX = true
                                stepDispatchedMutation = true
                            }
                        }
                        if !clickedViaAX {
                            let appEl = AXUIElementCreateApplication(app.pid)
                            var hitRef: AXUIElement?
                            if AXUIElementCopyElementAtPosition(appEl, Float(cx), Float(cy), &hitRef) == .success,
                               let hitEl = hitRef {
                                if AXUIElementPerformAction(hitEl, kAXPressAction as CFString) == .success
                                    || AXUIElementPerformAction(hitEl, kAXConfirmAction as CFString) == .success {
                                    clickedViaAX = true
                                    stepDispatchedMutation = true
                                }
                            }
                        }
                    }
                    if !clickedViaAX {
                        if continuityMode {
                            hidSession.click(x: cx, y: cy)
                            stepDispatchedMutation = true
                        } else if postBackgroundClickToPid(app.pid, x: cx, y: cy) {
                            stepDispatchedMutation = true
                        }
                    }
                    continue
                }
                var targetEl: AXUIElement?
                var targetNode: NodeRecord?
                if let uid = step.effectiveUid, uid.hasPrefix("@a") {
                    // The global UID table can still hold elements from a sibling window.
                    var pos = currentNodes.firstIndex(where: { $0.uid == uid })
                    if pos == nil {
                        runWalkAX()
                        pos = currentNodes.firstIndex(where: { $0.uid == uid })
                    }
                    if let pos {
                        targetEl = currentElements[pos]
                        targetNode = currentNodes[pos]
                    }
                } else if !stepHasExplicitUid, let idx = step.index, idx >= 1 {
                    if idx > currentElements.count {
                        runWalkAX()
                    }
                    if idx <= currentElements.count {
                        targetEl = currentElements[idx - 1]
                        targetNode = currentNodes[idx - 1]
                    }
                } else if !stepHasExplicitUid, let rawName = step.effectiveName?.lowercased() {
                    let roleFilter = step.role?.lowercased()
                    let candidates = rawName.split(separator: "|").map { String($0).trimmingCharacters(in: .whitespaces) }
                    let preferredRoles: Set<String>?
                    if roleFilter != nil {
                        preferredRoles = nil
                    } else if op == "set" {
                        preferredRoles = ["textfield", "textarea", "searchfield", "combobox"]
                    } else if op == "click" {
                        preferredRoles = [
                            "button", "link", "menuitem", "tab", "checkbox", "radiobutton",
                            "popupbutton", "switch", "disclosuretriangle", "row", "cell",
                            "textfield", "textarea", "searchfield", "combobox"
                        ]
                    } else {
                        preferredRoles = nil
                    }
                    let matchWinFrame = (initRootAttrs.w > 40 && initRootAttrs.h > 40)
                        ? CGRect(x: initRootAttrs.x, y: initRootAttrs.y, width: initRootAttrs.w, height: initRootAttrs.h)
                        : liveWindowFrame()
                    func matchInCurrentNodes() -> (AXUIElement, NodeRecord)? {
                        if let pos = matchAXNodeIndex(
                            nodes: currentNodes,
                            candidates: candidates,
                            roleFilter: roleFilter,
                            preferredRoles: preferredRoles,
                            winFrame: matchWinFrame,
                            winTitle: winTitle
                        ), pos < currentElements.count {
                            return (currentElements[pos], currentNodes[pos])
                        }
                        return nil
                    }
                    if let found = matchInCurrentNodes() {
                        targetEl = found.0
                        targetNode = found.1
                    } else {
                        runWalkAX()
                        if continuityMode && currentNodes.contains(where: isContinuityStatusOverlayNode) {
                            let liveTexts = latestLiveOCRTexts.isEmpty
                                ? (canPersistWindowState ? (state.latestOCRRecords[winKey] ?? []).map { $0.label } : [])
                                : latestLiveOCRTexts
                            if !liveTexts.isEmpty {
                                (currentNodes, currentElements) = filterStaleContinuityOverlayNodes(
                                    nodes: currentNodes,
                                    elements: currentElements,
                                    ocrTexts: liveTexts
                                )
                            }
                        }
                        if let found = matchInCurrentNodes() {
                            targetEl = found.0
                            targetNode = found.1
                        }
                    }
                }

                if targetEl == nil && (op == "click" || op == "longPress" || op == "move" || op == "set") {
                    if !AXIsProcessTrusted() {
                        return "Error: macOS Accessibility permission not granted (AXIsProcessTrusted=false) for fmu-ax (pid=\(getpid())); grant Accessibility to the host app (e.g. Devin.app / Antigravity.app) in System Settings > Privacy & Security > Accessibility"
                    }
                    let liveId = liveWindowIdentity()
                    let liveFrame = liveId.frame
                    let stepSurfaceCoverage = classifyAXSurface(
                        nodes: currentNodes,
                        winFrame: liveFrame,
                        winTitle: winTitle,
                        axTrusted: true,
                        prunedBrowserWebArea: skipWebArea && currentPrunedWebArea,
                        continuityMode: continuityMode
                    )
                    let isExplicitOCRUid = step.effectiveUid?.hasPrefix("@o") == true
                    var matchedOCRRec: NodeRecord? = nil
                    var ocrHandledError = false
                    var recoveredViaFreshBlindClick = false

                    func executeMatchedOCR(_ rec: NodeRecord) -> Bool {
                        if MenuBarController.shared.checkStopped() {
                            return false
                        }
                        let vx = rec.x + rec.w / 2
                        let vy = rec.y + rec.h / 2
                        if op == "set" {
                            guard let val = step.effectiveValue else {
                                if !(step.optional ?? false) {
                                    stepErrors.append("step \(i+1): set op requires 'value' (or 'text') parameter")
                                }
                                ocrHandledError = true
                                return true
                            }
                            if !continuityMode && !rootIsMain {
                                if !(step.optional ?? false) {
                                    stepErrors.append("step \(i+1) (set): OCR target \(rec.uid) refused on non-main window \"\(winTitle)\" because CGEvent.postToPid routes keys to AXMainWindow - no click/keystroke attempted")
                                }
                                ocrHandledError = true
                                return true
                            }
                            recordAgentCursor(uid: rec.uid, label: rec.label, x: vx, y: vy, lastOp: op)
                            if continuityMode {
                                hidSession.click(x: vx, y: vy)
                                stepDispatchedMutation = true
                                if !interruptibleSleep(ms: 200) { return false }
                                hidSession.keyChord("cmd+a")
                                if !interruptibleSleep(ms: 80) { return false }
                                hidSession.keyChord("backspace")
                                if !interruptibleSleep(ms: 100) { return false }
                                if !val.isEmpty {
                                    hidSession.typeText(val)
                                }
                            } else {
                                _ = postBackgroundClickToPid(app.pid, x: vx, y: vy)
                                postBatchedUnicodeTextToPid(app.pid, text: val)
                                stepDispatchedMutation = true
                            }
                        } else {
                            recordAgentCursor(uid: rec.uid, label: rec.label, x: vx, y: vy, lastOp: op)
                            if op == "click" {
                                if continuityMode {
                                    hidSession.click(x: vx, y: vy)
                                    stepDispatchedMutation = true
                                } else if postBackgroundClickToPid(app.pid, x: vx, y: vy) {
                                    stepDispatchedMutation = true
                                }
                            } else if op == "longPress" {
                                hidSession.longPress(x: vx, y: vy, durationMs: step.effectiveDurationMs ?? 650)
                                stepDispatchedMutation = true
                            }
                        }
                        if recoveredViaFreshBlindClick && stepDispatchedMutation {
                            batchRecoveredViaBlindClick = true
                            let targetDesc = step.effectiveName ?? rec.uid
                            ocrOutput.append("# ocr_recovery op=click target=\"\(targetDesc)\" pos=(\(vx),\(vy)) source=vision_window_ocr")
                        }
                        return true
                    }

                    let existingRecs = canPersistWindowState ? (state.latestOCRRecords[winKey] ?? []) : []
                    let ocrWindowID = liveOCRWindowID(
                        pid: app.pid, live: liveId, continuityMode: continuityMode,
                        hasExplicitWindowSelector: hasExplicitWindowSelector,
                        windowInfo: { CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] ?? [] }
                    )
                    let cacheStatus = evaluateOCRCacheFreshness(
                        meta: canPersistWindowState ? state.latestOCRMeta[winKey] : nil,
                        currentPid: app.pid,
                        liveWindowID: ocrWindowID,
                        liveTitle: liveId.title,
                        liveFrame: liveFrame,
                        hasRecords: !existingRecs.isEmpty
                    )

                    if isExplicitOCRUid, let uid = step.effectiveUid {
                        switch cacheStatus {
                        case .fresh:
                            switch matchOCRTargetSafely(records: existingRecs, uid: uid, name: nil, liveFrame: liveFrame, allowSubstring: false) {
                            case .matched(let rec):
                                if let meta = state.latestOCRMeta[winKey] {
                                    let vx = rec.x + rec.w / 2
                                    let vy = rec.y + rec.h / 2
                                    if let recheckErr = verifyLiveWindowBeforeDispatch(
                                        processAlive: liveId.alive,
                                        capturedWindowID: meta.windowID,
                                        liveWindowID: ocrWindowID,
                                        expectedTitle: meta.winTitle,
                                        liveTitle: liveId.title,
                                        capturedFrame: meta.frame,
                                        liveFrame: liveId.frame,
                                        clickPoint: CGPoint(x: vx, y: vy)
                                    ) {
                                        ocrHandledError = true
                                        if !(step.optional ?? false) {
                                            stepErrors.append(formatStaleOCRTargetError(stepIndex: i + 1, op: op, uid: uid, reason: recheckErr))
                                        }
                                    } else {
                                        matchedOCRRec = rec
                                    }
                                }
                            case .ambiguous(let query, let matches):
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append(formatAmbiguousOCRError(stepIndex: i + 1, op: op, query: query, matches: matches, includeUid: true))
                                }
                            case .outOfBounds(let rec):
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append(formatOutOfBoundsOCRError(stepIndex: i + 1, op: op, rec: rec))
                                }
                            case .notFound:
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append("step \(i+1) (\(op)): OCR target \(uid) not found in current OCR snapshot (count=\(existingRecs.count)); call app.ocr() to inspect @oN targets - no click/keystroke attempted")
                                }
                            }
                        case .stale(let reason):
                            ocrHandledError = true
                            if !(step.optional ?? false) {
                                stepErrors.append(formatStaleOCRTargetError(stepIndex: i + 1, op: op, uid: uid, reason: reason))
                            }
                        case .missing:
                            ocrHandledError = true
                            if !(step.optional ?? false) {
                                stepErrors.append(formatStaleOCRTargetError(stepIndex: i + 1, op: op, uid: uid, reason: "no_ocr_snapshot"))
                            }
                        }
                    } else if !stepHasExplicitUid, continuityMode, req.ocr != false, let rawName = step.effectiveName, !rawName.isEmpty {
                        // Preserve existing Continuity (iPhone Mirroring) named OCR flow
                        if cacheStatus == .fresh {
                            switch matchOCRTargetSafely(records: existingRecs, uid: nil, name: rawName, liveFrame: liveFrame, allowSubstring: true) {
                            case .matched(let rec):
                                matchedOCRRec = rec
                            case .ambiguous(let query, let matches):
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append(formatAmbiguousOCRError(stepIndex: i + 1, op: op, query: query, matches: matches, includeUid: true))
                                }
                            case .outOfBounds(let rec):
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append(formatOutOfBoundsOCRError(stepIndex: i + 1, op: op, rec: rec))
                                }
                            case .notFound:
                                break
                            }
                        }
                        if matchedOCRRec == nil && !ocrHandledError && req.ocr != false && CGPreflightScreenCaptureAccess() {
                            if MenuBarController.shared.checkStopped() {
                                return userStoppedErrorMessage
                            }
                            let refreshedOCR = performWindowOCRDetailed(
                                app: TargetApp(pid: app.pid, name: app.name, windowID: ocrWindowID),
                                winKey: stateWinKey,
                                winTitle: winTitle,
                                fallbackNodes: currentNodes,
                                baselineKey: stateBaselineKey,
                                preCaptured: cachedCapture,
                                requireExactWindow: true
                            )
                            if let cap = refreshedOCR.captured {
                                cachedCapture = cap
                            }
                            if MenuBarController.shared.checkStopped() {
                                return userStoppedErrorMessage
                            }
                            if !refreshedOCR.liveTexts.isEmpty {
                                latestLiveOCRTexts = refreshedOCR.liveTexts
                            }
                            if let reason = refreshedOCR.disconnectReason {
                                continuityDisconnectedReason = reason
                                stepErrors.append("step \(i+1) (\(op)): Continuity disconnected: \"\(reason)\" — lock the iPhone to reconnect")
                                ocrOutput.append(contentsOf: refreshedOCR.lines)
                                break
                            }
                            let matchFrame = (refreshedOCR.winFrame.width > 40 && refreshedOCR.winFrame.height > 40)
                                ? refreshedOCR.winFrame
                                : liveWindowFrame()
                            switch matchOCRTargetSafely(records: refreshedOCR.records, uid: nil, name: rawName, liveFrame: matchFrame, allowSubstring: true) {
                            case .matched(let rec):
                                matchedOCRRec = rec
                            case .ambiguous(let query, let matches):
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append(formatAmbiguousOCRError(stepIndex: i + 1, op: op, query: query, matches: matches, includeUid: true))
                                }
                            case .outOfBounds(let rec):
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append(formatOutOfBoundsOCRError(stepIndex: i + 1, op: op, rec: rec))
                                }
                            case .notFound:
                                break
                            }
                        }
                    } else if !stepHasExplicitUid,
                              case .axBlind(let blindReason, let chromeCount, _) = stepSurfaceCoverage,
                              let rawName = step.effectiveName, !rawName.isEmpty {
                        // Tightened automatic native blind-spot recovery:
                        // Strictly limited to named click, unique exact normalized label, fresh capture of exact target window,
                        // live identity/frame recheck before dispatch, no cached coordinate clicks, no unrelated text leaked.
                        if op != "click" {
                            blindSpotAttempted = true
                            blindSpotFailed = true
                            ocrHandledError = true
                            if !(step.optional ?? false) {
                                stepErrors.append(
                                    formatUnsupportedBlindSpotOpError(
                                        stepIndex: i + 1,
                                        op: op,
                                        requestedTarget: rawName,
                                        blindReason: blindReason,
                                        chromeNodeCount: chromeCount
                                    )
                                )
                            }
                        } else if blindSpotFailed {
                            ocrHandledError = true
                            if !(step.optional ?? false) {
                                stepErrors.append(
                                    formatBlindSpotStepError(
                                        stepIndex: i + 1,
                                        op: op,
                                        requestedTarget: rawName,
                                        blindReason: blindReason,
                                        chromeNodeCount: chromeCount,
                                        cause: .duplicateAttemptSuppressed,
                                        ocrCount: 0
                                    )
                                )
                            }
                        } else if req.ocr == false {
                            blindSpotAttempted = true
                            blindSpotFailed = true
                            ocrHandledError = true
                            if !(step.optional ?? false) {
                                stepErrors.append(
                                    formatBlindSpotStepError(
                                        stepIndex: i + 1,
                                        op: op,
                                        requestedTarget: rawName,
                                        blindReason: blindReason,
                                        chromeNodeCount: chromeCount,
                                        cause: .ocrDisabledByRequest,
                                        ocrCount: 0
                                    )
                                )
                            }
                        } else {
                            let srAllowed = CGPreflightScreenCaptureAccess()
                            probedScreenRecording = srAllowed
                            if !srAllowed {
                                blindSpotAttempted = true
                                blindSpotFailed = true
                                ocrHandledError = true
                                if !(step.optional ?? false) {
                                    stepErrors.append(
                                        formatBlindSpotStepError(
                                            stepIndex: i + 1,
                                            op: op,
                                            requestedTarget: rawName,
                                            blindReason: blindReason,
                                            chromeNodeCount: chromeCount,
                                            cause: .screenRecordingDenied,
                                            ocrCount: 0
                                        )
                                    )
                                }
                            } else {
                                blindSpotAttempted = true
                                let freshExactApp = TargetApp(pid: app.pid, name: app.name, windowID: liveId.windowID)
                                let gate = evaluateFreshBlindSpotClick(
                                    rawName: rawName,
                                    expectedTitle: winTitle,
                                    priorRecords: existingRecs,
                                    isStopped: { MenuBarController.shared.checkStopped() },
                                    performFreshCapture: {
                                        let refreshedOCR = performWindowOCRDetailed(
                                            app: freshExactApp,
                                            winKey: nil,
                                            winTitle: winTitle,
                                            fallbackNodes: [],
                                            baselineKey: nil,
                                            emitDiffSummary: false,
                                            preCaptured: nil,
                                            requireExactWindow: true,
                                            preferAccurate: containsNonASCII(rawName)
                                        )
                                        return (
                                            records: refreshedOCR.records,
                                            winFrame: refreshedOCR.winFrame,
                                            capturedWindowID: refreshedOCR.capturedWindowID,
                                            captured: refreshedOCR.captured != nil
                                        )
                                    },
                                    readLiveIdentity: { liveWindowIdentity() }
                                )
                                if canPersistWindowState && gate.disprovedPriorSnapshot {
                                    state.latestOCRMeta[winKey]?.mutatedSinceCapture = true
                                }
                                switch gate.result {
                                case .stopped:
                                    return userStoppedErrorMessage
                                case .matched(let rec, _, _):
                                    matchedOCRRec = rec
                                    recoveredViaFreshBlindClick = true
                                case .liveRecheckFailed(let recheckErr):
                                    if canPersistWindowState {
                                        state.latestOCRMeta[winKey]?.mutatedSinceCapture = true
                                    }
                                    blindSpotFailed = true
                                    ocrHandledError = true
                                    if !(step.optional ?? false) {
                                        stepErrors.append(
                                            formatLiveRecheckError(
                                                stepIndex: i + 1,
                                                op: op,
                                                target: rawName,
                                                reason: recheckErr
                                            )
                                        )
                                    }
                                case .ambiguous(let query, let matches):
                                    blindSpotFailed = true
                                    ocrHandledError = true
                                    if !(step.optional ?? false) {
                                        stepErrors.append(
                                            formatAmbiguousOCRError(
                                                stepIndex: i + 1,
                                                op: op,
                                                query: query,
                                                matches: matches,
                                                includeUid: false
                                            )
                                        )
                                    }
                                case .outOfBounds(let rec):
                                    blindSpotFailed = true
                                    ocrHandledError = true
                                    if !(step.optional ?? false) {
                                        stepErrors.append(formatOutOfBoundsOCRError(stepIndex: i + 1, op: op, rec: rec))
                                    }
                                case .notFound(let cause, let ocrCount):
                                    blindSpotFailed = true
                                    ocrHandledError = true
                                    if !(step.optional ?? false) {
                                        stepErrors.append(
                                            formatBlindSpotStepError(
                                                stepIndex: i + 1,
                                                op: op,
                                                requestedTarget: rawName,
                                                blindReason: blindReason,
                                                chromeNodeCount: chromeCount,
                                                cause: cause,
                                                ocrCount: ocrCount
                                            )
                                        )
                                    }
                                }
                            }
                        }
                    }

                    if let rec = matchedOCRRec {
                        if !executeMatchedOCR(rec) {
                            return userStoppedErrorMessage
                        }
                        continue
                    }
                    if ocrHandledError {
                        continue
                    }
                }

                guard var el = targetEl else {
                    if !(step.optional ?? false) {
                        let requestedTarget = step.explicitUidTarget
                            ?? step.index.map(String.init)
                            ?? step.effectiveName ?? ""
                        if requestedTarget.isEmpty {
                            stepErrors.append("step \(i+1) (\(op)): missing target (uid, name, or target)")
                        } else if skipWebArea && currentPrunedWebArea {
                            stepErrors.append("step \(i+1): target not found (\(requestedTarget)) — AXWebArea is pruned on browser apps; use surface=\"web\" / cua.listTabs() for page DOM or pass fullPage=true")
                        } else {
                            stepErrors.append("step \(i+1): target not found (\(requestedTarget))")
                        }
                    }
                    continue
                }
                func refreshAXTarget() -> Bool {
                    runWalkAX()
                    guard let uid = targetNode?.uid, let pos = currentNodes.firstIndex(where: { $0.uid == uid }) else {
                        if !(step.optional ?? false) {
                            stepErrors.append("step \(i+1): target not found (\(targetNode?.uid ?? ""))")
                        }
                        return false
                    }
                    el = currentElements[pos]
                    targetNode = currentNodes[pos]
                    return true
                }
                if op == "longPress" {
                    if MenuBarController.shared.checkStopped() {
                        return userStoppedErrorMessage
                    }
                    let attrs = readBatchedAttrs(el)
                    let vx = attrs.w > 0 ? attrs.x + attrs.w / 2 : (targetNode.map { $0.x + $0.w / 2 } ?? 0)
                    let vy = attrs.h > 0 ? attrs.y + attrs.h / 2 : (targetNode.map { $0.y + $0.h / 2 } ?? 0)
                    if vx > 0 || vy > 0 {
                        hidSession.longPress(x: vx, y: vy, durationMs: step.effectiveDurationMs ?? 650)
                        stepDispatchedMutation = true
                    } else if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1) (longPress): target has no screen bounds")
                    }
                    continue
                }

                if let rec = targetNode {
                    let vx = rec.w > 0 ? rec.x + rec.w / 2 : rec.x
                    let vy = rec.h > 0 ? rec.y + rec.h / 2 : rec.y
                    recordAgentCursor(uid: rec.uid, label: rec.label, x: vx, y: vy, lastOp: op)
                }

                if op == "move" {
                    continue
                } else if op == "click" {
                    if MenuBarController.shared.checkStopped() {
                        return userStoppedErrorMessage
                    }
                    if let rec = targetNode {
                        let liveEnabled = rec.enabled && readBatchedAttrs(el).enabled
                        if !liveEnabled,
                           let disabledOpen = detectDisabledNSOpenPanel(nodes: currentNodes),
                           disabledOpen.uid == rec.uid {
                            if !(step.optional ?? false) {
                                stepErrors.append("step \(i+1): native NSOpenPanel '\(rec.label)' button (\(rec.uid)) is disabled by macOS TCC/AppKit for synthetic AX selection; press key 'escape' to dismiss and use surface=\"web\" step {\"op\": \"upload\", \"uid\": \"...\", \"files\": [...]} via CDP DOM.setFileInputFiles")
                            }
                            continue
                        }
                    }
                    if targetNode?.role == "textfield" || targetNode?.role == "textarea" {
                        _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
                    }
                    var err = AXUIElementPerformAction(el, kAXPressAction as CFString)
                    if err == .invalidUIElement || err == .cannotComplete {
                        guard refreshAXTarget() else { continue }
                        if targetNode?.role == "textfield" || targetNode?.role == "textarea" {
                            _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
                        }
                        if MenuBarController.shared.checkStopped() {
                            return userStoppedErrorMessage
                        }
                        err = AXUIElementPerformAction(el, kAXPressAction as CFString)
                    }
                    if err != .success {
                        if MenuBarController.shared.checkStopped() {
                            return userStoppedErrorMessage
                        }
                        err = AXUIElementPerformAction(el, kAXConfirmAction as CFString)
                    }
                    if err != .success {
                        if MenuBarController.shared.checkStopped() {
                            return userStoppedErrorMessage
                        }
                        if let rec = targetNode, rec.w > 0 && rec.h > 0 {
                            if postBackgroundClickToPid(app.pid, x: rec.x + rec.w / 2, y: rec.y + rec.h / 2) {
                                err = .success
                            }
                        }
                    }
                    if err == .success {
                        stepDispatchedMutation = true
                    } else if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1): AXPress failed (\(err.rawValue))")
                    }
                } else {
                    guard let textStr = step.effectiveValue else {
                        if !(step.optional ?? false) {
                            stepErrors.append("step \(i+1): set op requires 'value' (or 'text') parameter")
                        }
                        continue
                    }
                    if MenuBarController.shared.checkStopped() {
                        return userStoppedErrorMessage
                    }
                    let expectedClean = cleanText(textStr as AnyObject)
                    let role = targetNode?.role ?? ""
                    let subrole = axString(el, kAXSubroleAttribute)
                    let isSecure = (subrole == "AXSecureTextField" || role == "securetextfield")
                    let isTextarea = (role == "textarea")
                    let inWebArea = isElementInWebArea(el)
                    let beforeDesc = isTextarea
                        ? collectDescendantStaticText(el)
                        : (text: "", staticCount: 0, childCount: 0)
                    let beforeRawVal = axString(el, kAXValueAttribute)
                    let beforeEffective = (!beforeDesc.text.isEmpty && (beforeDesc.staticCount > 1 || beforeDesc.text.count > beforeRawVal.count))
                        ? beforeDesc.text
                        : beforeRawVal
                    let isWebRichTextarea = isTextarea && inWebArea && (beforeDesc.childCount > 0)

                    var verified = false
                    var actualAfter = beforeEffective

                    // Pure AX attribute setting (clipboard-free; skipped on multi-block web rich-text to avoid corrupting cached kAXValueAttribute)
                    if !isWebRichTextarea {
                        _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
                        var err = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, textStr as CFTypeRef)
                        if err == .invalidUIElement || err == .cannotComplete {
                            guard refreshAXTarget() else { continue }
                            _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
                            err = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, textStr as CFTypeRef)
                        }
                        if err == .success {
                            stepDispatchedMutation = true
                        }
                        var check = verifyElementSetValue(
                            el,
                            role: role,
                            inWebArea: inWebArea,
                            isSecure: isSecure,
                            expectedClean: expectedClean,
                            usedPureAXOnlyOnWebRichText: false
                        )
                        if !check.verified {
                            if replaceViaAXSelectedText(el, text: textStr) {
                                stepDispatchedMutation = true
                            }
                            check = verifyElementSetValue(
                                el,
                                role: role,
                                inWebArea: inWebArea,
                                isSecure: isSecure,
                                expectedClean: expectedClean,
                                usedPureAXOnlyOnWebRichText: false
                            )
                        }
                        verified = check.verified
                        actualAfter = check.actual
                    }

                    // Non-destructive UTF-16 CGEvent typing fallback (strictly gated on rootIsMain; clipboard-free)
                    if !verified && rootIsMain {
                        if MenuBarController.shared.checkStopped() {
                            return userStoppedErrorMessage
                        }
                        _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
                        _ = AXUIElementPerformAction(el, kAXPressAction as CFString)
                        stepDispatchedMutation = true
                        if !interruptibleSleep(ms: 20) { return userStoppedErrorMessage }
                        _ = selectAllViaAX(el)
                        postKeyChordToPid(app.pid, chord: "cmd+a")
                        if !interruptibleSleep(ms: 15) { return userStoppedErrorMessage }
                        postKeyChordToPid(app.pid, chord: "backspace")
                        if !interruptibleSleep(ms: 20) { return userStoppedErrorMessage }

                        var canType = true
                        if isWebRichTextarea && !beforeEffective.isEmpty {
                            let afterClear = verifyElementSetValue(
                                el,
                                role: role,
                                inWebArea: inWebArea,
                                isSecure: isSecure,
                                expectedClean: "",
                                usedPureAXOnlyOnWebRichText: false
                            )
                            if !afterClear.verified && afterClear.actual.count >= beforeEffective.count {
                                canType = false
                                actualAfter = afterClear.actual
                            }
                        }
                        if canType {
                            if !textStr.isEmpty {
                                postBatchedUnicodeTextToPid(app.pid, text: textStr)
                                if !interruptibleSleep(ms: 30) { return userStoppedErrorMessage }
                            }
                            let check = verifyElementSetValue(
                                el,
                                role: role,
                                inWebArea: inWebArea,
                                isSecure: isSecure,
                                expectedClean: expectedClean,
                                usedPureAXOnlyOnWebRichText: false
                            )
                            verified = check.verified
                            actualAfter = check.actual
                        }
                    }

                    if verified {
                        stepDispatchedMutation = true
                    } else if !(step.optional ?? false) {
                        let uidLabel = targetNode?.uid ?? step.effectiveUid ?? step.effectiveName ?? role
                        let preview = redactSensitivePreview(actualAfter, label: targetNode?.label ?? "", isSecure: isSecure)
                        if !rootIsMain {
                            stepErrors.append("step \(i+1): set on \(role) \(uidLabel) could not verify value replacement on non-main window \"\(winTitle)\" (actual=\"\(preview)\"); CGEvent typing skipped to avoid leaking keys to AXMainWindow — use surface=\"web\" MV3 extension bridge")
                        } else if inWebArea {
                            stepErrors.append("step \(i+1): set on web \(role) \(uidLabel) could not verify value replacement (actual=\"\(preview)\"); for web rich-text/contenteditable editors in Chrome, use surface=\"web\" with the MV3 extension bridge")
                        } else {
                            stepErrors.append("step \(i+1): set on \(role) \(uidLabel) could not verify value replacement (actual=\"\(preview)\")")
                        }
                    }
                }
            default:
                if !(step.optional ?? false) {
                    stepErrors.append("step \(i+1): unsupported op '\(op)'; supported ops: click, longPress, set, move, type, key, scroll, drag, swipe, menu, wait, settle, ocr, screenshot")
                }
            }
        }
    }

    if MenuBarController.shared.checkStopped() {
        return userStoppedErrorMessage
    }

    let hasMoveStep = (req.steps ?? []).contains { $0.effectiveOp == "move" }
    let hasSnapshotStep = (req.steps ?? []).contains { $0.effectiveOp == "snapshot" }
    let hasDiffStep = (req.steps ?? []).contains { $0.effectiveOp == "diff" }
    let explicitDiff: Bool? = req.diff ?? (hasDiffStep ? true : (hasSnapshotStep && !didMutate ? false : nil))
    let useDiff = !hasQuery && (explicitDiff ?? ((didMutate || hasMoveStep) && hadBaseline))

    var newCrc: String
    if didMutate {
        let settled = settleAndWalkAXTree(
            root: root,
            winKey: winKey,
            pid: app.pid,
            cachedNodes: currentNodes,
            cachedElements: currentElements,
            prevCrc: prevCrc,
            query: req.query,
            shouldSettle: req.settle ?? true,
            skipWebArea: skipWebArea,
            persistState: canPersistWindowState
        )
        if MenuBarController.shared.checkStopped() {
            return userStoppedErrorMessage
        }
        currentNodes = settled.nodes
        currentElements = settled.elements
        newCrc = settled.crc
        currentPrunedWebArea = settled.prunedWebArea
        if canPersistWindowState && !hasQuery && !currentNodes.isEmpty {
            state.latestWindowNodes[winKey] = currentNodes
            state.latestWindowElements[winKey] = currentElements
        }
        if let disabledOpen = detectDisabledNSOpenPanel(nodes: currentNodes),
           !stepErrors.contains(where: { $0.contains("NSOpenPanel") }) {
            stepErrors.append("native NSOpenPanel file sheet detected with disabled '\(disabledOpen.label)' button (\(disabledOpen.uid)) — macOS TCC blocks synthetic AX file-panel confirmation; press key 'escape' to dismiss and use surface=\"web\" step {\"op\": \"upload\", \"uid\": \"...\", \"files\": [...]} via CDP DOM.setFileInputFiles")
        }
    } else if didWait && !isPureScreenshotOnly {
        runWalkAX()
        if MenuBarController.shared.checkStopped() {
            return userStoppedErrorMessage
        }
        newCrc = crc32(currentNodes.map { $0.compactLine }.joined(separator: "\n"))
        if canPersistWindowState && !hasQuery {
            _ = state.consumeDirtyState(app.pid)
            state.windowSyncedSeq[winKey] = state.currentPidSeq(app.pid)
            if !currentNodes.isEmpty {
                state.latestWindowNodes[winKey] = currentNodes
                state.latestWindowElements[winKey] = currentElements
            }
        }
    } else {
        newCrc = crc32(currentNodes.map { $0.compactLine }.joined(separator: "\n"))
    }

    let shouldAutoEmptyOCR = !isPureScreenshotOnly
        && (currentNodes.isEmpty || continuityMode)
        && ocrOutput.isEmpty
        && !hasQuery
        && req.ocr != false
        && !blindSpotAttempted
        && !blindSpotFailed
    if req.ocr == true || shouldAutoEmptyOCR {
        if didMutate && continuityMode {
            if !interruptibleSleep(ms: 220) {
                return userStoppedErrorMessage
            }
        }
        if MenuBarController.shared.checkStopped() {
            return userStoppedErrorMessage
        }
        probedScreenRecording = CGPreflightScreenCaptureAccess()
        let ocrRes = performWindowOCRDetailed(
            app: app,
            winKey: stateWinKey,
            winTitle: winTitle,
            fallbackNodes: currentNodes,
            baselineKey: stateBaselineKey,
            emitDiffSummary: (req.ocr != true && useDiff),
            preCaptured: cachedCapture,
            requireExactWindow: requireExactCapture
        )
        if MenuBarController.shared.checkStopped() {
            return userStoppedErrorMessage
        }
        ocrOutput.append(contentsOf: ocrRes.lines)
        if !ocrRes.liveTexts.isEmpty {
            latestLiveOCRTexts = ocrRes.liveTexts
        }
        if let reason = ocrRes.disconnectReason {
            continuityDisconnectedReason = reason
        }
    } else if continuityMode && canPersistWindowState && latestLiveOCRTexts.isEmpty {
        latestLiveOCRTexts = (state.latestOCRRecords[winKey] ?? []).map { $0.label }
    }

    if continuityMode && !latestLiveOCRTexts.isEmpty && currentNodes.contains(where: isContinuityStatusOverlayNode) {
        let filtered = filterStaleContinuityOverlayNodes(
            nodes: currentNodes,
            elements: currentElements,
            ocrTexts: latestLiveOCRTexts
        )
        if filtered.0.count != currentNodes.count {
            currentNodes = filtered.0
            currentElements = filtered.1
            newCrc = crc32(currentNodes.map { $0.compactLine }.joined(separator: "\n"))
            if canPersistWindowState && !hasQuery {
                if currentNodes.isEmpty {
                    state.latestWindowNodes.removeValue(forKey: winKey)
                    state.latestWindowElements.removeValue(forKey: winKey)
                } else {
                    state.latestWindowNodes[winKey] = currentNodes
                    state.latestWindowElements[winKey] = currentElements
                }
            }
        }
    }

    if canPersistWindowState && !isPureScreenshotOnly && shouldUpdateWindowBaseline(
        hasQuery: hasQuery,
        currentNodesEmpty: currentNodes.isEmpty,
        continuityMode: continuityMode,
        hasLiveOCR: !latestLiveOCRTexts.isEmpty
    ) {
        state.windowBaselines[baselineKey] = currentNodes
        state.windowCrc[baselineKey] = newCrc
    }

    let rootAttrs = readBatchedAttrs(root)
    let winBounds = CGRect(
        x: rootAttrs.x,
        y: rootAttrs.y,
        width: max(200, rootAttrs.w),
        height: max(140, rootAttrs.h)
    )
    MenuBarController.shared.updateAppWindowPreview(
        pid: app.pid,
        windowID: app.windowID,
        appName: app.name,
        winTitle: winTitle,
        winRect: winBounds,
        nodes: currentNodes,
        cursor: state.agentCursors[agentId],
        forceCapture: didMutate
    )

    let elapsedMs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1_000_000.0
    let headerFrame = (canPersistWindowState && (state.lastReportedWinFrame[winKey]?.width ?? 0) > 40) ? state.lastReportedWinFrame[winKey]! : winBounds

    var out: [String] = []
    let docKey = "\(agentId)|\(app.name)"
    let isFirstDoc = !state.documentedApps.contains(docKey)
    state.documentedApps.insert(docKey)

    var header = "# app=\"\(app.name)\" pid=\(app.pid) win=\"\(winTitle)\""
    if !rootIsMain {
        header += " main=false"
    }
    if agentId != "default" {
        header += " agent=\"\(agentId)\""
    }
    if (agentId != "default" || hasMoveStep), let cur = state.agentCursors[agentId] {
        header += " cursor=\(cur.uid)@(\(cur.x),\(cur.y))"
    }
    header += " els=\(currentNodes.count) crc=\(newCrc) obs=\(state.currentPidSeq(app.pid)) ms=\(String(format: "%.1f", elapsedMs))"
    if req.bounds == true || continuityMode {
        header += " frame=\(Int(headerFrame.minX)),\(Int(headerFrame.minY)),\(Int(headerFrame.width)),\(Int(headerFrame.height))"
    }
    if isFirstDoc || (req.showDocs == true) {
        header += "\n# api: click(uid|name|x,y|rx=,ry=), longPress(uid|name|x,y|rx=,ry=,ms?), set(uid|name,value), move(uid|name|x,y|rx=,ry=), type(value), key(chord), scroll(dir|dy?,x=,y= or rx=,ry=,count?), snapshot() for full AX, diff() for changes, swipe(dir|x1,y1,x2,y2,count?), menu([path]), ocr(), screenshot(path?)"
    }
    out.append(header)
    if skipWebArea && currentPrunedWebArea {
        out.append("# web_area: pruned (use surface=\"web\" / cua.listTabs() for page DOM, or pass fullPage=true to include AXWebArea)")
    }
    if !isPureScreenshotOnly && !hasQuery {
        let finalFrame = (rootAttrs.w > 40 && rootAttrs.h > 40)
            ? CGRect(x: rootAttrs.x, y: rootAttrs.y, width: rootAttrs.w, height: rootAttrs.h)
            : CGRect.zero
        let finalCoverage = classifyAXSurface(
            nodes: currentNodes,
            winFrame: finalFrame,
            winTitle: winTitle,
            axTrusted: true,
            prunedBrowserWebArea: skipWebArea && currentPrunedWebArea,
            continuityMode: continuityMode
        )
        if case .axBlind(let blindReason, let chromeCount, let contentCount) = finalCoverage,
           latestLiveOCRTexts.isEmpty,
           !batchRecoveredViaBlindClick {
            let isFirstBlindDoc = !canPersistWindowState || !state.documentedBlindWindows.contains(baselineKey)
            if canPersistWindowState {
                state.documentedBlindWindows.insert(baselineKey)
            }
            out.append(
                formatAXBlindNotice(
                    reason: blindReason,
                    chromeNodeCount: chromeCount,
                    contentNodeCount: contentCount,
                    screenRecordingPermitted: probedScreenRecording,
                    includeHint: isFirstBlindDoc || probedScreenRecording == false
                )
            )
        }
    }

    if !stepErrors.isEmpty {
        out.append("! errors: \(stepErrors.joined(separator: "; "))")
    }
    if let probe = scrollProbe {
        let status = probe.moved?() == true ? "AX movement observed" : "AX movement unconfirmed. Target the pane with rx,ry or x,y and check app.snapshot()"
        out.append("# scroll at=(\(probe.point.x),\(probe.point.y)) \(status)")
    }
    if !ocrOutput.isEmpty {
        out.append(contentsOf: ocrOutput)
    }

    var nodeLines: [String] = []
    if isPureScreenshotOnly {
        nodeLines = []
    } else if useDiff && !prevNodes.isEmpty {
        if prevCrc == newCrc {
            nodeLines.append("= unchanged (crc=\(newCrc))")
        } else {
            let delta = computeUidDiff(oldNodes: prevNodes, newNodes: currentNodes)
            nodeLines.append(contentsOf: delta.isEmpty ? ["= unchanged (crc=\(newCrc))"] : delta)
        }
    } else {
        nodeLines = currentNodes.map { $0.compactLine }
    }
    if req.bounds == true {
        nodeLines = appendNodeBoxes(nodeLines, nodes: currentNodes + prevNodes)
    }
    out.append(contentsOf: nodeLines)
    return out.joined(separator: "\n")
}

enum DecodedBatchRequest {
    case ok(BatchRequest)
    case err(String)
}

func decodeBatchRequestOrError(_ rawData: Data) -> DecodedBatchRequest {
    if let req = try? JSONDecoder().decode(BatchRequest.self, from: rawData) {
        return .ok(req)
    }
    guard let jsonObj = try? JSONSerialization.jsonObject(with: rawData, options: []),
          let dict = jsonObj as? [String: Any] else {
        return .err("Error: invalid JSON request")
    }
    if let stepsVal = dict["steps"], !(stepsVal is NSNull) {
        guard let stepsArr = stepsVal as? [Any] else {
            return .err("Error: 'steps' must be a JSON array of step objects")
        }
        for (idx, item) in stepsArr.enumerated() {
            if !(item is [String: Any]) {
                return .err("Error: step \(idx + 1) must be a JSON object")
            }
        }
    }
    return .err("Error: invalid request schema")
}

let defaultSocketPath = ProcessInfo.processInfo.environment["FMU_AX_SOCK"] ?? "/tmp/fmu-ax.sock"

func trySendToDaemon(socketPath: String, payload: String, timeoutSec: Double? = nil) -> String? {
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard fd >= 0 else { return nil }
    defer { close(fd) }
    if let t = timeoutSec {
        var tv = timeval(tv_sec: Int(t), tv_usec: Int32((t - Double(Int(t))) * 1_000_000))
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
    }

    var addr = sockaddr_un()
    addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
    addr.sun_family = sa_family_t(AF_UNIX)
    let pathBytes = socketPath.utf8CString
    guard pathBytes.count <= MemoryLayout.size(ofValue: addr.sun_path) else { return nil }
    withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
        ptr.withMemoryRebound(to: CChar.self, capacity: pathBytes.count) { dst in
            for i in 0..<pathBytes.count { dst[i] = pathBytes[i] }
        }
    }

    let addrLen = socklen_t(MemoryLayout<sockaddr_un>.size)
    let connected = withUnsafePointer(to: &addr) { ptr in
        ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
            connect(fd, sa, addrLen)
        }
    }
    guard connected == 0 else { return nil }

    var data = Array((payload + "\n").utf8)
    _ = write(fd, &data, data.count)
    shutdown(fd, SHUT_WR)

    var responseData = Data()
    var buf = [UInt8](repeating: 0, count: 8192)
    while true {
        let n = read(fd, &buf, buf.count)
        if n <= 0 { break }
        responseData.append(buf, count: n)
    }
    return String(data: responseData, encoding: .utf8)
}

func runDaemon(socketPath: String) -> Never {
    signal(SIGPIPE, SIG_IGN)
    unlink(socketPath)
    let serverFd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard serverFd >= 0 else {
        fputs("Failed to create socket\n", stderr)
        exit(1)
    }

    var addr = sockaddr_un()
    addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
    addr.sun_family = sa_family_t(AF_UNIX)
    let pathBytes = socketPath.utf8CString
    withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
        ptr.withMemoryRebound(to: CChar.self, capacity: pathBytes.count) { dst in
            for i in 0..<pathBytes.count { dst[i] = pathBytes[i] }
        }
    }

    let addrLen = socklen_t(MemoryLayout<sockaddr_un>.size)
    let bound = withUnsafePointer(to: &addr) { ptr in
        ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
            bind(serverFd, sa, addrLen)
        }
    }
    guard bound == 0, listen(serverFd, 32) == 0 else {
        fputs("Failed to bind/listen on \(socketPath)\n", stderr)
        exit(1)
    }

    let acceptQueue = DispatchQueue(label: "fmu.daemon.accept", qos: .userInteractive)
    acceptQueue.async {
        while true {
            let clientFd = accept(serverFd, nil, nil)
            if clientFd < 0 { continue }
            DispatchQueue.global(qos: .userInteractive).async {
                var reqData = Data()
                var buf = [UInt8](repeating: 0, count: 8192)
                while true {
                    let n = read(clientFd, &buf, buf.count)
                    if n <= 0 { break }
                    reqData.append(buf, count: n)
                    if reqData.last == UInt8(ascii: "\n") { break }
                }
                let trimmed = String(data: reqData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if trimmed.isEmpty {
                    close(clientFd)
                    return
                }
                let resp: String
                if let cleanData = trimmed.data(using: .utf8) {
                    switch decodeBatchRequestOrError(cleanData) {
                    case .ok(let req):
                        resp = executeRequest(req)
                    case .err(let errMsg):
                        resp = errMsg
                    }
                } else {
                    resp = "Error: invalid JSON request"
                }
                var outBytes = Array(resp.utf8)
                _ = write(clientFd, &outBytes, outBytes.count)
                close(clientFd)
            }
        }
    }

    if ProcessInfo.processInfo.environment["FMU_MENUBAR"] != "0" {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        MenuBarController.shared.setup(socketPath: socketPath)
        app.run()
    } else {
        dispatchMain()
    }
    exit(0)
}

let args = CommandLine.arguments
if args.count >= 2 && args[1] == "--daemon" {
    let sock = args.count >= 3 ? args[2] : defaultSocketPath
    runDaemon(socketPath: sock)
}

let rawPayload: String
if args.count >= 2 {
    if args[1] == "--reset" || args[1] == "reset" {
        rawPayload = "{\"reset\":true,\"resume\":true}"
    } else if args[1] == "--stop" || args[1] == "stop" {
        rawPayload = "{\"stop\":true}"
    } else if args[1] == "--resume" || args[1] == "resume" {
        rawPayload = "{\"resume\":true}"
    } else if args[1] == "--status" || args[1] == "status" {
        rawPayload = "{\"statusBar\":true}"
    } else if args[1] == "--highlight" || args[1] == "highlight" {
        rawPayload = "{\"highlightWindow\":true}"
    } else {
        rawPayload = args[1]
    }
} else if isatty(STDIN_FILENO) == 0 {
    let stdinData = FileHandle.standardInput.readDataToEndOfFile()
    rawPayload = String(data: stdinData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    if rawPayload.isEmpty {
        fputs("Usage: fmu-ax '<json-batch>' | fmu-ax --stop | fmu-ax --resume | fmu-ax --status | fmu-ax --reset | fmu-ax --daemon [socket-path]\n", stderr)
        exit(2)
    }
} else {
    fputs("Usage: fmu-ax '<json-batch>' | fmu-ax --stop | fmu-ax --resume | fmu-ax --status | fmu-ax --reset | fmu-ax --daemon [socket-path]\n", stderr)
    exit(2)
}

if let daemonResp = trySendToDaemon(socketPath: defaultSocketPath, payload: rawPayload) {
    print(daemonResp)
    exit(0)
}

guard let reqData = rawPayload.data(using: .utf8) else {
    fputs("Invalid JSON request\n", stderr)
    exit(2)
}

switch decodeBatchRequestOrError(reqData) {
case .ok(let req):
    print(executeRequest(req))
case .err(let errMsg):
    if errMsg == "Error: invalid JSON request" {
        fputs("Invalid JSON request\n", stderr)
        exit(2)
    }
    print(errMsg)
}
