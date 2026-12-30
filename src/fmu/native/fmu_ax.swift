// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import AppKit
import ApplicationServices
import Carbon.HIToolbox
import CoreGraphics
import CryptoKit
import Darwin
import Foundation
import ImageIO
import ScreenCaptureKit
import Vision
import VideoToolbox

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

struct WindowClip: Codable {
    let x, y, w, h: Double

    func rect(in frame: CGRect) -> CGRect {
        guard w > 0, h > 0 else { return .null }
        return CGRect(x: frame.minX + x, y: frame.minY + y, width: w, height: h).intersection(frame)
    }
}

enum OCRMode: String, Codable { case auto, delta, full }

struct NativeExpectation: Codable {
    let axLabel: String?
    let ocrText: String?
    let visualChange: Bool?
    let timeoutMs: Int?
}

struct StepSpec: Codable {
    let caption: String?
    let w, h: Int?
    let expect: NativeExpectation?
    let timeoutMs, quietMs, minChangedPx: Int?
    let ocrMode: OCRMode?
    let button: String?
    let clicks: Int?
    let modifiers: [String]?
    let clip: WindowClip?
    let allowForegroundFallback: Bool?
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
        case caption, w, h
        case timeoutMs, quietMs, minChangedPx, ocrMode, expect
        case button, clicks, modifiers
        case clip, allowForegroundFallback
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

        self.caption = decodeStr(.caption)
        self.w = decodeInt(.w)
        self.h = decodeInt(.h)
        self.expect = try c.decodeIfPresent(NativeExpectation.self, forKey: .expect)
        self.timeoutMs = try c.decodeIfPresent(Int.self, forKey: .timeoutMs)
        self.quietMs = try c.decodeIfPresent(Int.self, forKey: .quietMs)
        self.minChangedPx = try c.decodeIfPresent(Int.self, forKey: .minChangedPx)
        self.ocrMode = try c.decodeIfPresent(OCRMode.self, forKey: .ocrMode)
        self.op = parsedOp
        self.button = try c.decodeIfPresent(String.self, forKey: .button)
        self.clicks = try c.decodeIfPresent(Int.self, forKey: .clicks)
        self.modifiers = try c.decodeIfPresent([String].self, forKey: .modifiers)
        self.action = parsedAction
        self.uid = decodeStr(.uid)
        self.ref = decodeStr(.ref)
        self.target = parsedTarget
        self.selector = decodeStr(.selector)
        self.clip = try c.decodeIfPresent(WindowClip.self, forKey: .clip)
        self.allowForegroundFallback = try c.decodeIfPresent(Bool.self, forKey: .allowForegroundFallback)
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
        try c.encodeIfPresent(caption, forKey: .caption)
        try c.encodeIfPresent(w, forKey: .w)
        try c.encodeIfPresent(h, forKey: .h)
        try c.encodeIfPresent(expect, forKey: .expect)
        try c.encodeIfPresent(timeoutMs, forKey: .timeoutMs)
        try c.encodeIfPresent(quietMs, forKey: .quietMs)
        try c.encodeIfPresent(minChangedPx, forKey: .minChangedPx)
        try c.encodeIfPresent(ocrMode, forKey: .ocrMode)
        try c.encodeIfPresent(clip, forKey: .clip)
        try c.encodeIfPresent(allowForegroundFallback, forKey: .allowForegroundFallback)
        try c.encodeIfPresent(op, forKey: .op)
        try c.encodeIfPresent(button, forKey: .button)
        try c.encodeIfPresent(clicks, forKey: .clicks)
        try c.encodeIfPresent(modifiers, forKey: .modifiers)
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
        case "waitforvisualchange": return "waitForVisualChange"
        case "waitforvisualquiet": return "waitForVisualQuiet"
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

struct AnnotationSpec: Codable {
    enum Kind: String, Codable { case box, circle, arrow, step, label, card }
    let target: StepSpec
    var kind: Kind? = nil
    var step: Int? = nil
    var text: String? = nil
    var id: String? = nil
    var color: String? = nil
    var ttlMs: Int? = nil
    var includeInCapture: Bool? = nil

    var rgb: UInt32? {
        switch color ?? "accent" {
        case "accent": return 0x095c49
        case "ocean": return 0x0b6bcb
        case "signal": return 0xb53f15
        case let hex where hex.count == 7 && hex.hasPrefix("#"): return UInt32(hex.dropFirst(), radix: 16)
        default: return nil
        }
    }
}

enum AnnotationClear: Codable {
    case all, ids([String])
    init(from decoder: Decoder) throws {
        let value = try decoder.singleValueContainer()
        if (try? value.decode(Bool.self)) == true { self = .all }
        else { self = .ids(try value.decode([String].self)) }
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .all: try c.encode(true)
        case .ids(let ids): try c.encode(ids)
        }
    }
}

struct BatchRequest: Codable {
    let annotate: [AnnotationSpec]?
    let clearAnnotations: AnnotationClear?
    let previewSteps: [StepSpec]?
    let dryRun, includeInCapture: Bool?
    let ttlMs: Int?
    let observe: String?
    let abortOnModal: Bool?
    let expect: NativeExpectation?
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
    let full: Bool?
    let rootUid: String?
    let allowCrossSpace: Bool?
    let allowForegroundFallback: Bool?
    let clip: WindowClip?
    let fullPage: Bool?
    let includeWebArea: Bool?
    let settle: Bool?
    let reset: Bool?
    let showDocs: Bool?
    let ocr: Bool?
    let ocrMode: OCRMode?
    let getCursors: Bool?
    let stop: Bool?
    let resume: Bool?
    let statusBar: Bool?
    let requestAccessibility: Bool?
    let requestScreenCapture: Bool?
    let clickStatusBar: Bool?
    let highlightWindow: Bool?
    let togglePreview: Bool?
    let livePreview: Bool?
    let toggleZoom: Bool?
    let liveView: Bool?
    let popover: Bool?
    let selectSession: String?
    let keepAlive: Bool?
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
    var cfHashToUid: [String: [UInt: String]] = [:]
    var structKeyToUid: [String: String] = [:]
    var windowBaselines: [String: [NodeRecord]] = [:]
    var windowCrc: [String: String] = [:]
    var snapshots: [String: WindowSnapshots] = [:]
    var lastOCRSummaryTexts: [String: [String]] = [:]
    var cachedAppWindows: [String: AXUIElement] = [:]
    var appCache: [String: TargetApp] = [:]
    var appPidByKey: [String: pid_t] = [:]
    var wokenPids: Set<pid_t> = []
    var pendingLazyWalk: Set<pid_t> = []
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
        structKeyToUid = structKeyToUid.filter { !$0.key.hasPrefix(exactWinPrefix) }
        cfHashToUid = cfHashToUid.filter { !$0.key.hasPrefix(exactWinPrefix) }
        snapshots = snapshots.filter { !$0.key.hasPrefix(exactWinPrefix) }
        windowBaselines = windowBaselines.filter { !$0.key.contains(exactBaseNeedle) }
        windowCrc = windowCrc.filter { !$0.key.contains(exactBaseNeedle) }
        lastOCRSummaryTexts = lastOCRSummaryTexts.filter { !$0.key.contains(exactBaseNeedle) }
        documentedBlindWindows = Set(documentedBlindWindows.filter { !$0.contains(exactBaseNeedle) })
        agentCursorWinKey = agentCursorWinKey.filter { !$0.value.hasPrefix(exactWinPrefix) }
        wokenPids.remove(oldPid)
        pendingLazyWalk.remove(oldPid)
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
        windowBaselines.removeAll()
        windowCrc.removeAll()
        snapshots.removeAll()
        lastOCRSummaryTexts.removeAll()
        cachedAppWindows.removeAll()
        appCache.removeAll()
        appPidByKey.removeAll()
        wokenPids.removeAll()
        pendingLazyWalk.removeAll()
        documentedApps.removeAll()
        documentedBlindWindows.removeAll()
        agentCursors.removeAll()
        agentCursorWinKey.removeAll()
        observerLock.lock()
        dirtyElementHashes.removeAll()
        structuralDirtyPids.removeAll()
        observerLock.unlock()
    }

    func registerElement(_ el: AXUIElement, winKey: String, structKey: String, usedInPass: inout Set<String>) -> String {
        let h = CFHash(el)
        let uid: String
        if let existing = cfHashToUid[winKey]?[h], !usedInPass.contains(existing) {
            uid = existing
        } else if let existingByStruct = structKeyToUid[structKey],
                  !usedInPass.contains(existingByStruct) {
            uid = existingByStruct
            cfHashToUid[winKey, default: [:]][h] = uid
        } else {
            uid = "@a\(nextUidCounter)"
            nextUidCounter += 1
            cfHashToUid[winKey, default: [:]][h] = uid
        }
        usedInPass.insert(uid)
        structKeyToUid[structKey] = uid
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
let treeAttrsCF = (batchAttrNames + [kAXChildrenAttribute as String]) as CFArray
let clickAttrsCF = (batchAttrNames + [kAXFocusedAttribute as String, kAXSelectedAttribute as String]) as CFArray

struct FastAXAttrs {
    var children: [AXUIElement] = []
    var focused = ""
    var selected = ""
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

private let modalAttrs = [kAXChildrenAttribute as String, "AXSheets"] as CFArray

func modalChildren(_ root: AXUIElement) -> (children: [AXUIElement], sheets: [AXUIElement]) {
    var values: CFArray?
    if AXUIElementCopyMultipleAttributeValues(root, modalAttrs, [], &values) == .success,
       let pair = values as? [AnyObject], pair.count == 2 {
        return (pair[0] as? [AXUIElement] ?? [], pair[1] as? [AXUIElement] ?? [])
    }
    var sheets: CFTypeRef?
    AXUIElementCopyAttributeValue(root, "AXSheets" as CFString, &sheets)
    return (axChildren(root), sheets as? [AXUIElement] ?? [])
}

func readBatchedAttrs(_ el: AXUIElement, children: Bool = false, click: Bool = false) -> FastAXAttrs {
    var out = FastAXAttrs()
    var valuesRef: CFArray?
    let names = children ? treeAttrsCF : click ? clickAttrsCF : batchAttrsCF
    let err = AXUIElementCopyMultipleAttributeValues(el, names, [], &valuesRef)
    if err == .success, let cfArr = valuesRef, CFArrayGetCount(cfArr) == CFArrayGetCount(names) {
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
        if children { out.children = item(8) as? [AXUIElement] ?? [] }
        if click {
            out.focused = cleanText(item(8))
            out.selected = cleanText(item(9))
        }
        return out
    }
    let rawRole = axString(el, kAXRoleAttribute)
    out.role = rawRole.hasPrefix("AX") ? String(rawRole.dropFirst(2)).lowercased() : rawRole.lowercased()
    out.subrole = axString(el, kAXSubroleAttribute)
    out.title = axString(el, kAXTitleAttribute)
    out.desc = axString(el, kAXDescriptionAttribute)
    out.value = axString(el, kAXValueAttribute)
    if children { out.children = axChildren(el) }
    if click {
        out.focused = axString(el, kAXFocusedAttribute)
        out.selected = axString(el, kAXSelectedAttribute)
    }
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
        let manualErr = AXUIElementSetAttributeValue(appElement, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        let enhErr = AXUIElementSetAttributeValue(appElement, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        if manualErr == .success || enhErr == .success {
            state.pendingLazyWalk.insert(pid)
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

func supportsAXClick(_ element: AXUIElement) -> Bool {
    var actions: CFArray?
    guard AXUIElementCopyActionNames(element, &actions) == .success,
          let names = actions as? [String] else { return false }
    return names.contains(kAXPressAction) || names.contains(kAXConfirmAction)
}

func walkAXTree(
    _ root: AXUIElement,
    winKey: String,
    token: SnapshotToken,
    rootUid: String? = nil,
    query: String? = nil,
    maxElements: Int = 300,
    skipWebArea: Bool = false
) -> AXSnapshot {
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
    let rootAttrs = readBatchedAttrs(root, children: true)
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
        let el = stack.removeLast()
        let elHash = CFHash(el)
        if !visitedHashes.insert(elHash).inserted {
            continue
        }
        visited += 1
        let attrs = visited == 1 ? rootAttrs : readBatchedAttrs(el, children: true)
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
        let children = attrs.children
        var val = attrs.value
        if role == "textarea" && !children.isEmpty {
            let desc = collectDescendantStaticText(el, initialChildren: children)
            if !desc.text.isEmpty && (desc.staticCount > 1 || desc.text.count > val.count) {
                val = desc.text
            }
        }

        let clickableContainer = (role == "group" || role == "image") && children.count <= 3
            && !label.isEmpty && supportsAXClick(el)
        if (clickableContainer || interactiveRoles.contains(role)) && (!label.isEmpty || !val.isEmpty || role == "textfield" || role == "searchfield" || role == "textarea" || role == "sheet" || role == "dialog") {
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
                let baseKey = "\(winKey)|\(rootUid ?? "")|\(role)|\(label)"
                let occ = (structCounts[baseKey] ?? 0) + 1
                structCounts[baseKey] = occ
                let structKey = "\(baseKey)#\(occ)"
                let uid = state.registerElement(el, winKey: winKey, structKey: structKey, usedInPass: &usedInPass)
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
                stack.append(contentsOf: others.reversed())
                stack.append(contentsOf: sheets.reversed())
            } else {
                stack.append(contentsOf: children.reversed())
            }
        }
    }
    return AXSnapshot(token: token, nodes: records, elements: elements, prunedWebArea: didPruneWebArea,
                      visited: visited, truncated: records.count >= maxElements || visited >= 2800)
}

func refreshDirtyLeavesInPlace(
    nodes: [NodeRecord],
    elements: [AXUIElement],
    dirtyHashes: Set<UInt>,
    refreshValueBearers: Bool
) -> [NodeRecord]? {
    guard !nodes.isEmpty, nodes.count == elements.count else { return nil }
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
    let deadline = DispatchTime.now() + .milliseconds(60)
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
        if axString(el, kAXRoleAttribute) == "AXWindow" {
            AXUIElementSetMessagingTimeout(el, 0)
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
    return wins.contains(where: { !axChildren($0).isEmpty })
}

func findApp(nameOrBundle: String, launchIfNeeded: Bool = true) -> TargetApp? {
    let lower = nameOrBundle.lowercased()
    let state = EngineState.shared
    if let cached = state.appCache[lower] {
        if isProcessAndAXAlive(cached.pid) {
            if state.cachedAppWindows.keys.contains(where: { $0.hasPrefix("\(cached.pid)|") }) {
                // resolveTargetWindow checks the selected window and its live title.
                return cached
            }
            if !launchIfNeeded || hasReadyAXWindow(cached.pid) {
                return cached
            }
        }
        state.appCache.removeValue(forKey: lower)
        state.invalidateAppWindows(forPid: cached.pid)
    }

    let matches = NSWorkspace.shared.runningApplications.filter {
        !$0.isTerminated && ($0.localizedName?.lowercased() == lower || $0.bundleIdentifier?.lowercased() == lower)
    }
    if let match = matches.first, matches.count == 1 || match.bundleIdentifier?.lowercased() == lower {
        let pid = match.processIdentifier
        if isProcessAndAXAlive(pid) && (!launchIfNeeded || hasReadyAXWindow(pid)) {
            let found = TargetApp(pid: pid, name: match.localizedName ?? nameOrBundle)
            if launchIfNeeded { state.appCache[lower] = found }
            return found
        }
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
                    if !launchIfNeeded || hasReadyAXWindow(pid) {
                        state.appCache[lower] = found
                        return found
                    }
                }
            }
        }
    }
    let ws = NSWorkspace.shared
    let runningApps = ws.runningApplications.filter { !$0.isTerminated }
    let primaryMatches = runningApps.filter {
        ($0.localizedName?.lowercased() == lower) || ($0.bundleIdentifier?.lowercased() == lower)
    }
    let primaryPids = Set(primaryMatches.map { $0.processIdentifier })
    let fallbackMatches = runningApps.filter {
        !primaryPids.contains($0.processIdentifier)
            && (
                ($0.bundleURL?.deletingPathExtension().lastPathComponent.lowercased() == lower)
                    || ($0.executableURL?.lastPathComponent.lowercased() == lower)
            )
    }
    for match in (primaryMatches + fallbackMatches) {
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
        for _ in 0..<120 {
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
    var seen: Set<UInt> = []
    var wins: [AXUIElement] = []
    var sharingControls: [AXUIElement] = []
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
            // ScreenCaptureKit inserts a separate AXDialog for each sharing
            // button. Keep it accessible without renumbering app windows.
            if subrole == "AXDialog" {
                let children = axChildren(w)
                if children.count == 1, axString(children[0], kAXTitleAttribute) == "WindowSharingSessionButton" {
                    sharingControls.append(w)
                    return
                }
            }
            wins.append(w)
        }
    }
    var ref: CFTypeRef?
    if AXUIElementCopyAttributeValue(appEl, kAXWindowsAttribute as CFString, &ref) == .success,
       let wArr = ref as? [AXUIElement] {
        for w in wArr { addWin(w) }
        if includeOffSpace && wArr.isEmpty {
            for w in offSpaceWindows(pid) { addWin(w, fromOffSpaceProbe: true) }
        }
    }
    if AXUIElementCopyAttributeValue(appEl, kAXMainWindowAttribute as CFString, &ref) == .success,
       let mainWin = ref {
        addWin(mainWin as! AXUIElement)
    }
    if AXUIElementCopyAttributeValue(appEl, kAXFocusedWindowAttribute as CFString, &ref) == .success,
       let focWin = ref {
        addWin(focWin as! AXUIElement)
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
    return wins + sharingControls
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
    urlFilter: String? = nil,
    allowCrossSpace: Bool = false,
    wakeAX: Bool = true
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

    func windowMatches(_ win: AXUIElement, allowHostFallback: Bool, title: String? = nil) -> Bool {
        let titleLower = (title ?? axString(win, kAXTitleAttribute)).lowercased()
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

    let appEl = AXUIElementCreateApplication(app.pid)
    if wakeAX { wakeLazyAXIfNeeded(app.pid, appElement: appEl) }
    if let cached = state.cachedAppWindows[cacheKey] {
        if axString(cached, kAXRoleAttribute) == "AXWindow" {
            let liveTitle = axString(cached, kAXTitleAttribute)
            let filterStillMatches = !hasStringFilter
                || windowMatches(cached, allowHostFallback: true, title: liveTitle)
            if filterStillMatches && (!state.isStructurallyDirty(app.pid) || !axChildren(cached).isEmpty) {
                return .matched(cached, liveTitle)
            }
        }
        state.cachedAppWindows.removeValue(forKey: cacheKey)
    }

    var wins = collectAppWindows(app.pid, includeOffSpace: allowCrossSpace)

    if let idx = windowIndex {
        if idx < 1 || idx > wins.count {
            for _ in 0..<3 {
                Thread.sleep(forTimeInterval: 0.05)
                wins = collectAppWindows(app.pid, includeOffSpace: allowCrossSpace)
                if idx >= 1 && idx <= wins.count { break }
            }
        }
        guard idx >= 1 && idx <= wins.count else {
            let avail = describeAvailableWindows(app.pid, wins)
            return .notFound("Error: window index \(idx) out of range for \(app.name) (available windows: \(avail))")
        }
        let chosen = wins[idx - 1]
        state.cachedAppWindows[cacheKey] = chosen
        return .matched(chosen, axString(chosen, kAXTitleAttribute))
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

        func search(_ list: [AXUIElement]) -> AXUIElement? {
            if let direct = findMatch(in: list, allowHostFallback: false) {
                return direct
            }
            if extractUrlHost(wfLower) != nil || extractUrlHost(ufLower) != nil {
                return findMatch(in: list, allowHostFallback: true)
            }
            return nil
        }

        var matched = search(wins)
        if matched == nil {
            for _ in 0..<3 {
                Thread.sleep(forTimeInterval: 0.05)
                wins = collectAppWindows(app.pid, includeOffSpace: allowCrossSpace)
                matched = search(wins)
                if matched != nil { break }
            }
        }
        guard let win = matched else {
            let avail = describeAvailableWindows(app.pid, wins)
            let descFilter = (!wf.isEmpty && !uf.isEmpty)
                ? "window=\"\(wf)\" url=\"\(uf)\""
                : "\"\(!wf.isEmpty ? wf : uf)\""
            return .notFound("Error: window matching \(descFilter) not found in \(app.name) (available windows: \(avail))")
        }
        state.cachedAppWindows[cacheKey] = win
        return .matched(win, axString(win, kAXTitleAttribute))
    }

    if !wins.isEmpty {
        let first = wins.first(where: { isWindowMain(app.pid, $0) && !axChildren($0).isEmpty })
            ?? wins.first(where: { !axChildren($0).isEmpty })
            ?? wins[0]
        if !hasFilter {
            state.cachedAppWindows[cacheKey] = first
        }
        return .matched(first, axString(first, kAXTitleAttribute))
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

let FMU_EVENT_TAG: Int64 = 0x464D555F43554101

// postToPid bypasses WindowServer's conversion from screen to window coordinates.
@_silgen_name("CGEventSetWindowLocation")
private func CGEventSetWindowLocation(_ event: CGEvent, _ location: CGPoint)

enum FMUEventPoster {
    static let source: CGEventSource? = {
        let source = CGEventSource(stateID: .privateState)
        source?.userData = FMU_EVENT_TAG
        source?.localEventsSuppressionInterval = 0.0
        return source
    }()

    static func mouse(_ type: CGEventType, at point: CGPoint, button: CGMouseButton = .left,
                      window: SnapshotToken? = nil, clicks: Int = 1, flags: CGEventFlags = []) -> CGEvent? {
        guard let source, let event = CGEvent(mouseEventSource: source, mouseType: type,
                                             mouseCursorPosition: point, mouseButton: button) else { return nil }
        event.flags = flags
        event.setIntegerValueField(.eventSourceUserData, value: FMU_EVENT_TAG)
        event.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
        if let window {
            let windowID = window.windowId
            guard windowID != kCGNullWindowID else { return nil }
            CGEventSetWindowLocation(event, CGPoint(x: point.x - window.frame.minX, y: point.y - window.frame.minY))
            // AppKit reads NSEvent.windowNumber separately from the two hit-test fields.
            event.setIntegerValueField(CGEventField(rawValue: 51)!, value: Int64(windowID))
            // Both the window under the pointer and the window handling the event.
            event.setIntegerValueField(CGEventField(rawValue: 91)!, value: Int64(windowID))
            event.setIntegerValueField(CGEventField(rawValue: 92)!, value: Int64(windowID))
        }
        return event
    }

    static func key(_ code: CGKeyCode, down: Bool, flags: CGEventFlags = [], modifier: Bool = false) -> CGEvent? {
        guard let source, let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) else { return nil }
        if modifier { event.type = .flagsChanged }
        event.flags = flags
        event.setIntegerValueField(.eventSourceUserData, value: FMU_EVENT_TAG)
        return event
    }

    static func scroll(at point: CGPoint, dx: Int32, dy: Int32) -> CGEvent? {
        guard let source, let event = CGEvent(scrollWheelEvent2Source: source, units: .pixel,
                                               wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0) else { return nil }
        event.location = point
        event.setIntegerValueField(.eventSourceUserData, value: FMU_EVENT_TAG)
        return event
    }

    static func post(_ event: CGEvent, to pid: pid_t?) {
        if let pid { event.postToPid(pid) }
        else { event.post(tap: .cghidEventTap) }
    }
}

// Native requests run serially under EngineState.lock. Stop and termination can arrive
// concurrently, so posting a down event and saving its matching up must be atomic.
final class HeldInputGuard {
    static let shared = HeldInputGuard()
    private let lock = NSLock()
    private var held: [(name: String, up: CGEvent, pid: pid_t?)] = []
    private var released: [String] = []
    private var terminating = false
    private var signals: [DispatchSourceSignal] = []
    private var daemonSocketPath: String?

    func registerDaemonSocket(_ path: String) {
        lock.lock()
        daemonSocketPath = path
        lock.unlock()
    }

    private func cleanupDaemonSocket() {
        lock.lock()
        let path = daemonSocketPath
        daemonSocketPath = nil
        lock.unlock()
        if let path = path {
            unlink(path)
        }
    }

    func installExitHandlers() {
        atexit {
            HeldInputGuard.shared.releaseAll(terminating: true)
            HeldInputGuard.shared.cleanupDaemonSocket()
        }
        // Dispatch off the signal stack. Neither NSLock nor CoreGraphics is async-signal-safe.
        for number in [SIGINT, SIGTERM, SIGHUP] {
            signal(number, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: number, queue: .global(qos: .userInteractive))
            source.setEventHandler {
                HeldInputGuard.shared.releaseAll(terminating: true)
                HeldInputGuard.shared.cleanupDaemonSocket()
                if #available(macOS 14.0, *) { WindowStreamPool.shared.shutdown() }
                _exit(128 + number)
            }
            signals.append(source)
            source.resume()
        }
    }

    func beginRequest() {
        lock.lock()
        released.removeAll()
        lock.unlock()
    }

    func press(_ name: String, down: CGEvent, up: CGEvent, to pid: pid_t? = nil) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard !terminating, !MenuBarController.shared.checkStopped() else { return false }
        held.append((name, up, pid))
        FMUEventPoster.post(down, to: pid)
        return true
    }

    func drag(_ event: CGEvent) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard let button = held.last, !MenuBarController.shared.checkStopped() else { return false }
        button.up.location = event.location
        CGWarpMouseCursorPosition(event.location)
        FMUEventPoster.post(event, to: button.pid)
        return true
    }

    func lift() {
        lock.lock()
        defer { lock.unlock() }
        if let entry = held.popLast() { FMUEventPoster.post(entry.up, to: entry.pid) }
    }

    func releaseAll(terminating: Bool = false) {
        lock.lock()
        defer { lock.unlock() }
        if terminating { self.terminating = true }
        while let entry = held.popLast() {
            FMUEventPoster.post(entry.up, to: entry.pid)
            released.append(entry.name)
        }
    }

    var receipt: String {
        lock.lock()
        defer { lock.unlock() }
        return " released=" + String(decoding: try! JSONEncoder().encode(released), as: UTF8.self)
    }
}

func modifierFlags(_ modifiers: [String]) -> CGEventFlags? {
    var flags: CGEventFlags = []
    for modifier in modifiers {
        switch modifier.lowercased().trimmingCharacters(in: .whitespaces) {
        case "cmd", "command", "super", "meta": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "alt", "opt", "option": flags.insert(.maskAlternate)
        case "ctrl", "control": flags.insert(.maskControl)
        default: return nil
        }
    }
    return flags
}

struct MouseClick {
    let button: CGMouseButton
    let down: CGEventType
    let up: CGEventType
    let count: Int
    let flags: CGEventFlags
    var isPlain: Bool { button == .left && count == 1 && flags.isEmpty }

    init?(button: String, clicks: Int, modifiers: [String]) {
        guard (1...3).contains(clicks), let flags = modifierFlags(modifiers) else { return nil }
        switch button.lowercased() {
        case "left": (self.button, down, up) = (.left, .leftMouseDown, .leftMouseUp)
        case "right": (self.button, down, up) = (.right, .rightMouseDown, .rightMouseUp)
        case "middle": (self.button, down, up) = (.center, .otherMouseDown, .otherMouseUp)
        default: return nil
        }
        count = clicks
        self.flags = flags
    }
}

let specialKeyMap: [String: CGKeyCode] = [
    "return": 36, "enter": 76, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "clear": 71, "up": 126, "down": 125, "left": 123, "right": 124,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117, "help": 114,
    "keypad0": 82, "keypad1": 83, "keypad2": 84, "keypad3": 85, "keypad4": 86,
    "keypad5": 87, "keypad6": 88, "keypad7": 89, "keypad8": 91, "keypad9": 92,
    "keypaddecimal": 65, "keypadmultiply": 67, "keypadplus": 69, "keypadclear": 71,
    "keypaddivide": 75, "keypadenter": 76, "keypadminus": 78, "keypadequals": 81
]

final class FMUKeyboardLayout {
    typealias Key = (code: CGKeyCode, flags: CGEventFlags)
    typealias Table = [Character: Key]
    static let shared = FMUKeyboardLayout()
    private var cached: Table?
    private var observer: NSObjectProtocol?

    // TIS and notification delivery both run on the main queue.
    private func current() -> Table {
        if let cached { return cached }
        if observer == nil {
            let name = Notification.Name(kTISNotifySelectedKeyboardInputSourceChanged as String)
            observer = DistributedNotificationCenter.default().addObserver(forName: name, object: nil, queue: .main) {
                [weak self] _ in self?.cached = nil
            }
        }
        guard let source = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue() else { return [:] }
        let table = Self.translate(source)
        cached = table
        return table
    }

    static func translate(_ source: TISInputSource) -> Table {
        guard let property = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else { return [:] }
        let data = Unmanaged<CFData>.fromOpaque(property).takeUnretainedValue()
        return withExtendedLifetime(data) {
            guard let bytes = CFDataGetBytePtr(data) else { return [:] }
            let layout = UnsafeRawPointer(bytes).assumingMemoryBound(to: UCKeyboardLayout.self)
            let keyboard = UInt32(LMGetKbdType())
            var table: Table = [:]
            // Prefer the fewest modifiers. Never substitute a keypad or function key for a symbol.
            let layers: [(UInt32, CGEventFlags)] = [
                (0, []), (UInt32(shiftKey), .maskShift), (UInt32(optionKey), .maskAlternate),
                (UInt32(shiftKey | optionKey), [.maskShift, .maskAlternate])
            ]
            for (modifiers, flags) in layers {
                for code in Array(CGKeyCode(0)...50) + [93, 94, 95] {
                    var dead: UInt32 = 0
                    var units = [UniChar](repeating: 0, count: 8)
                    var length = 0
                    let status = UCKeyTranslate(layout, code, UInt16(kUCKeyActionDown), modifiers >> 8, keyboard,
                                                UInt32(kUCKeyTranslateNoDeadKeysMask), &dead, units.count, &length, &units)
                    guard status == noErr, length > 0 else { continue }
                    let text = String(decoding: units.prefix(length), as: UTF16.self)
                    if text.count == 1, let character = text.first, table[character] == nil {
                        table[character] = (code, flags)
                    }
                }
            }
            return table
        }
    }

    func character(_ ch: Character) -> Key? {
        if ch == "\n" || ch == "\r" { return (36, []) }
        if ch == "\t" { return (48, []) }
        let table = Thread.isMainThread ? current() : DispatchQueue.main.sync { self.current() }
        return table[ch]
    }

    func chord(_ chord: String, layout: Table? = nil) -> Key? {
        var parts = chord.lowercased().components(separatedBy: "+").map { $0.trimmingCharacters(in: .whitespaces) }
        var name = parts.removeLast()
        if name.isEmpty && parts.last == "" {
            parts.removeLast()
            name = "+"
        }
        guard let flags = modifierFlags(parts) else { return nil }
        if let code = specialKeyMap[name] { return (code, flags) }
        guard name.count == 1, let ch = name.first,
              let key = layout.map({ $0[ch] }) ?? character(ch) else { return nil }
        return (key.code, key.flags.union(flags))
    }
}

@discardableResult
func postKeyChordToPid(_ pid: pid_t, chord: String) -> Bool {
    guard let key = FMUKeyboardLayout.shared.chord(chord),
          let down = FMUEventPoster.key(key.code, down: true, flags: key.flags),
          let up = FMUEventPoster.key(key.code, down: false, flags: key.flags),
          HeldInputGuard.shared.press("key:\(key.code)", down: down, up: up, to: pid) else { return false }
    HeldInputGuard.shared.lift()
    return true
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

enum BackgroundClickResult {
    case success, noop, failed, stopped
}

func postBackgroundClickToPid(_ pid: pid_t, window: SnapshotToken, x: Int, y: Int,
                              click: MouseClick, changed: () -> Bool) -> BackgroundClickResult {
    let pt = CGPoint(x: x, y: y)
    for count in 1...click.count {
        guard let down = FMUEventPoster.mouse(click.down, at: pt, button: click.button, window: window,
                                              clicks: count, flags: click.flags),
              let up = FMUEventPoster.mouse(click.up, at: pt, button: click.button, window: window,
                                            clicks: count, flags: click.flags) else { return .failed }
        guard HeldInputGuard.shared.press("mouse:\(click.button.rawValue)", down: down, up: up, to: pid) else {
            return .stopped
        }
        HeldInputGuard.shared.lift()
    }
    // Check responsive controls early, retaining the 80 ms window for delayed changes.
    for delay in [2, 8, 30, 40] {
        guard interruptibleSleep(ms: delay) else { return .stopped }
        if changed() { return .success }
    }
    return .noop
}

func clickAXDigest(_ element: AXUIElement) -> String? {
    let a = readBatchedAttrs(element, click: true)
    guard !a.role.isEmpty else { return nil }
    return crc32([a.role, a.title, a.desc, a.value, String(a.enabled),
                  a.focused, a.selected]
                  .joined(separator: "\n"))
}

func clickPixels(_ capture: WindowCapture, x: Int, y: Int) -> Data? {
    let clip = WindowClip(x: Double(x) - capture.token.frame.minX - 24,
                          y: Double(y) - capture.token.frame.minY - 24, w: 48, h: 48)
    guard let image = capture.cropped(to: clip)?.image,
          let context = CGContext(data: nil, width: 24, height: 24, bitsPerComponent: 8, bytesPerRow: 96,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
          let data = context.data else { return nil }
    context.draw(image, in: CGRect(x: 0, y: 0, width: 24, height: 24))
    return Data(bytes: data, count: 24 * 96)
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
    let options: CGWindowListOption = windowID == kCGNullWindowID ? .optionAll : .optionIncludingWindow
    guard let infoList = CGWindowListCopyWindowInfo(options, windowID) as? [[String: Any]] else {
        return (false, nil)
    }
    if windowID != kCGNullWindowID {
        for entry in infoList {
            let wid = (entry[kCGWindowNumber as String] as? UInt32) ?? 0
            if wid == windowID, entry[kCGWindowOwnerPID as String] as? pid_t == pid {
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
        return (false, nil)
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

    init(app: TargetApp, rootWin: AXUIElement, reportedOrigin: (x: Int, y: Int)) {
        self.app = app
        self.rootWin = rootWin
        self.reportedOrigin = reportedOrigin
        self.settledOrigin = reportedOrigin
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
            guard interruptibleSleep(ms: 35) else { return }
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
                    hold(at: focusPt, ms: 30)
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

    private func move(to point: CGPoint, settleMs: Int) -> Bool {
        guard !MenuBarController.shared.checkStopped() else { return false }
        CGWarpMouseCursorPosition(point)
        CGAssociateMouseAndMouseCursorPosition(1)
        guard interruptibleSleep(ms: settleMs), let move = FMUEventPoster.mouse(.mouseMoved, at: point) else { return false }
        FMUEventPoster.post(move, to: nil)
        return interruptibleSleep(ms: 25)
    }

    private func hold(at point: CGPoint, ms: Int) {
        guard let down = FMUEventPoster.mouse(.leftMouseDown, at: point),
              let up = FMUEventPoster.mouse(.leftMouseUp, at: point),
              HeldInputGuard.shared.press("mouse:0", down: down, up: up) else { return }
        guard interruptibleSleep(ms: ms) else {
            HeldInputGuard.shared.releaseAll()
            return
        }
        HeldInputGuard.shared.lift()
    }

    func click(x: Int, y: Int) {
        ensureReady()
        let point = translate(x, y)
        guard move(to: point, settleMs: 35) else { return }
        hold(at: point, ms: 70)
        _ = interruptibleSleep(ms: 120)
    }

    func longPress(x: Int, y: Int, durationMs: Int = 650) {
        ensureReady()
        let point = translate(x, y)
        guard move(to: point, settleMs: 35) else { return }
        hold(at: point, ms: min(max(durationMs, 150), 5000))
        _ = interruptibleSleep(ms: 140)
    }

    func scroll(x: Int, y: Int, dx: Int, dy: Int) {
        ensureReady()
        let pt = translate(x, y)
        guard move(to: pt, settleMs: 30) else { return }
        let mag = max(abs(dx), abs(dy))
        let steps = max(5, min(16, mag / 65))
        let stepDy = dy == 0 ? Int32(0) : Int32(dy / steps != 0 ? dy / steps : (dy > 0 ? 1 : -1))
        let stepDx = dx == 0 ? Int32(0) : Int32(dx / steps != 0 ? dx / steps : (dx > 0 ? 1 : -1))
        for _ in 0..<steps {
            guard let ev = FMUEventPoster.scroll(at: pt, dx: stepDx, dy: stepDy) else { return }
            FMUEventPoster.post(ev, to: nil)
            guard interruptibleSleep(ms: 18) else { return }
        }
        _ = interruptibleSleep(ms: 120)
    }

    func drag(fromX: Int, fromY: Int, toX: Int, toY: Int, durationMs: Int = 220) {
        ensureReady()
        let clampedMs = min(max(durationMs, 80), 2500)
        let start = translate(fromX, fromY)
        let end = translate(toX, toY)
        guard move(to: start, settleMs: 30),
              let down = FMUEventPoster.mouse(.leftMouseDown, at: start),
              let up = FMUEventPoster.mouse(.leftMouseUp, at: start),
              HeldInputGuard.shared.press("mouse:0", down: down, up: up) else { return }
        defer { HeldInputGuard.shared.releaseAll() }
        guard interruptibleSleep(ms: 50) else { return }
        let segments = max(8, min(24, clampedMs / 20))
        for s in 1...segments {
            let t = Double(s) / Double(segments)
            let p = CGPoint(x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t)
            guard let event = FMUEventPoster.mouse(.leftMouseDragged, at: p),
                  HeldInputGuard.shared.drag(event),
                  interruptibleSleep(ms: max(10, clampedMs / segments)) else { return }
        }
        HeldInputGuard.shared.lift()
        _ = interruptibleSleep(ms: 120)
    }

    private func postKeyPlan(_ plan: [ContinuityKeyEventSpec], isChord: Bool = false) {
        defer { HeldInputGuard.shared.releaseAll() }
        // The plan is nested. Its matching releases carry the prior modifier flags.
        for (spec, release) in zip(plan, plan.reversed()) {
            if spec.isKeyDown {
                guard let down = FMUEventPoster.key(spec.virtualKey, down: true, flags: CGEventFlags(rawValue: spec.flagsRaw),
                                                    modifier: spec.isFlagsChanged),
                      let up = FMUEventPoster.key(release.virtualKey, down: false, flags: CGEventFlags(rawValue: release.flagsRaw),
                                                  modifier: release.isFlagsChanged),
                      HeldInputGuard.shared.press("key:\(spec.virtualKey)", down: down, up: up) else { return }
            } else {
                HeldInputGuard.shared.lift()
            }
            // Continuity latches modifier state asynchronously.
            let delay: Int
            if spec.isFlagsChanged {
                delay = spec.isKeyDown ? (isChord ? 55 : 20) : (isChord ? 30 : 20)
            } else {
                delay = spec.isKeyDown ? (isChord ? 35 : 14) : (isChord ? 40 : 16)
            }
            guard interruptibleSleep(ms: delay) else { return }
        }
    }

    func keyChord(_ chord: String) {
        guard let key = FMUKeyboardLayout.shared.chord(chord) else { return }
        ensureReady()
        postKeyPlan(buildContinuityKeyEventPlan(code: key.code, flags: key.flags), isChord: true)
    }

    func typeText(_ text: String) {
        ensureReady()
        for ch in text {
            guard !MenuBarController.shared.checkStopped() else { return }
            if let key = FMUKeyboardLayout.shared.character(ch) {
                postKeyPlan(buildContinuityKeyEventPlan(code: key.code, flags: key.flags))
            } else {
                var u16 = Array(String(ch).utf16)
                guard let down = FMUEventPoster.key(0, down: true),
                      let up = FMUEventPoster.key(0, down: false) else { return }
                down.keyboardSetUnicodeString(stringLength: u16.count, unicodeString: &u16)
                up.keyboardSetUnicodeString(stringLength: u16.count, unicodeString: &u16)
                guard HeldInputGuard.shared.press("key:0", down: down, up: up) else { return }
                guard interruptibleSleep(ms: 15) else { return }
                HeldInputGuard.shared.lift()
                guard interruptibleSleep(ms: 20) else { return }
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
    let ocrItems = recognizeTextWithFallback(cgImg, preferAccurate: false)
    let w = clipW > 0 ? clipW : Double(cgImg.width)
    let h = clipH > 0 ? clipH : Double(cgImg.height)
    let elapsedMs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1_000_000.0
    var lines = ["# image-ocr count=\(ocrItems.count) ms=\(String(format: "%.1f", elapsedMs))"]
    for (idx, item) in ocrItems.enumerated() {
        let rx = Int(round(clipX + item.box.midX * w))
        let ry = Int(round(clipY + (1 - item.box.midY) * h))
        let rw = max(1, Int(round(item.box.width * w)))
        let rh = max(1, Int(round(item.box.height * h)))
        lines.append("@ocr\(idx + 1) canvas-text \"\(item.text)\" (\(rx),\(ry)) [\(rw)x\(rh)]")
    }
    return lines.joined(separator: "\n")
}

func recognizeText(_ image: CGImage, accurate: Bool) -> [(text: String, box: CGRect)] {
    let request = VNRecognizeTextRequest()
    configureVisionTextRequest(request, accurate: accurate)
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    try? handler.perform([request])
    return (request.results ?? []).prefix(80).compactMap { observation in
        guard let text = observation.topCandidates(1).first?.string.trimmingCharacters(in: .whitespacesAndNewlines),
              !text.isEmpty else { return nil }
        return (text, observation.boundingBox)
    }
}

func recognizeTextWithFallback(_ image: CGImage, preferAccurate: Bool) -> [(text: String, box: CGRect)] {
    if !preferAccurate {
        let fast = recognizeText(image, accurate: false)
        if !fast.isEmpty || MenuBarController.shared.checkStopped() { return fast }
    }
    return recognizeText(image, accurate: true)
}

// MARK: - Window streams

struct FrameGate {
    static let cols = 256, rows = 160
    private var luma = [UInt8](repeating: 0, count: cols * rows)
    private var initialized = false

    // Each changed sample represents its cell, in backing pixels. Count only
    // cells inside the wait clip, even if edits on both sides span the clip.
    struct Change {
        var changedRect = CGRect.null
        var clippedRect = CGRect.null
        var changedPixels: CGFloat = 0
    }

    mutating func sample(_ buffer: CVPixelBuffer, clip: CGRect? = nil) -> Change? {
        guard CVPixelBufferLockBaseAddress(buffer, .readOnly) == kCVReturnSuccess else { return nil }
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(buffer) else { return nil }
        let width = CVPixelBufferGetWidth(buffer), height = CVPixelBufferGetHeight(buffer)
        let stride = CVPixelBufferGetBytesPerRow(buffer)
        let cols = min(width, Self.cols), rows = min(height, Self.rows)
        var change = Change()
        for row in 0..<rows {
            let y = row * height / rows, endY = (row + 1) * height / rows
            let pixels = (base + ((y + endY) / 2) * stride).assumingMemoryBound(to: UInt8.self)
            for col in 0..<cols {
                let x = col * width / cols, endX = (col + 1) * width / cols
                let p = pixels + ((x + endX) / 2) * 4
                let value = (29 * Int(p[0]) + 150 * Int(p[1]) + 77 * Int(p[2])) >> 8
                let i = row * cols + col
                if initialized && abs(Int(luma[i]) - value) <= 6 { continue }
                luma[i] = UInt8(value)
                if !initialized { continue }
                let cell = CGRect(x: x, y: y, width: endX - x, height: endY - y)
                change.changedRect = change.changedRect.union(cell)
                let part = clip.map { cell.intersection($0) } ?? cell
                if !part.isEmpty {
                    change.clippedRect = change.clippedRect.union(part)
                    change.changedPixels += part.width * part.height
                }
            }
        }
        if !initialized {
            initialized = true
            change.changedRect = CGRect(x: 0, y: 0, width: width, height: height)
        }
        return change.changedRect.isNull ? nil : change
    }
}

private func visualClock() -> Double { ProcessInfo.processInfo.systemUptime }

// Serial native requests allow a single waiter per window. The sample queue
// publishes pixels and the corresponding change history together.
final class VisualFrames {
    let frame: CGRect
    private let condition = NSCondition()
    private var gate = FrameGate()
    private var history = FrameHistory()
    private var image: CGImage?
    private var capturedAt = 0.0
    private var invalidatedAt = 0.0
    private var failed = false
    private var receiving = false
    private var waitClip: CGRect?
    private var minPixels: CGFloat = 1
    private var lastChange = 0.0
    private var match: (Int, CGRect, Double)?

    init(frame: CGRect) { self.frame = frame }

    var isAvailable: Bool {
        condition.lock()
        defer { condition.unlock() }
        return !failed
    }

    func invalidate() {
        condition.lock()
        invalidatedAt = visualClock()
        condition.unlock()
    }

    func stop() {
        condition.lock()
        failed = true
        condition.broadcast()
        condition.unlock()
    }

    func latestFrame(generation: UInt64, windowID: CGWindowID, maxAgeMs: Int) -> WindowCapture? {
        condition.lock()
        defer { condition.unlock() }
        guard !failed, let image, capturedAt > invalidatedAt,
              visualClock() - capturedAt <= Double(maxAgeMs) / 1000 else { return nil }
        let token = SnapshotToken(windowId: windowID, frame: frame, generation: generation)
        return WindowCapture(history: history, image: image, token: token)
    }

    func interrupted() {
        condition.lock()
        receiving = false
        capturedAt = 0
        condition.broadcast()
        condition.unlock()
    }

    func receive(_ buffer: CVPixelBuffer, at time: Double, fromStream: Bool = true) {
        let sx = CGFloat(CVPixelBufferGetWidth(buffer)) / frame.width
        let sy = CGFloat(CVPixelBufferGetHeight(buffer)) / frame.height
        let toPoints = CGAffineTransform(scaleX: 1 / sx, y: 1 / sy)
        condition.lock()
        defer { condition.unlock() }
        // A late screenshot must never roll the gate back after stream delivery.
        guard !failed, fromStream || !receiving else { return }
        receiving = fromStream
        let clip = waitClip?.applying(CGAffineTransform(scaleX: sx, y: sy))
        guard let change = gate.sample(buffer, clip: clip) else {
            capturedAt = time
            return
        }
        var converted: CGImage?
        guard VTCreateCGImageFromCVPixelBuffer(buffer, options: nil, imageOut: &converted) == noErr,
              let converted else {
            failed = true
            condition.broadcast()
            return
        }
        let first = image == nil
        history.advance(change.changedRect.applying(toPoints))
        image = converted
        capturedAt = time
        if first || change.changedPixels > 0 { lastChange = visualClock() }
        if !first && change.changedPixels >= minPixels && match == nil {
            match = (history.stamp.seq, change.clippedRect.applying(toPoints), lastChange)
        }
        condition.broadcast()
    }

    func wait(clip: CGRect?, minChangedPx: Int, quietMs: Int?, until deadline: Double,
              poll: (() -> Void)? = nil) -> String {
        condition.lock()
        defer { waitClip = nil; condition.unlock() }
        waitClip = clip
        match = nil
        minPixels = CGFloat(max(1, minChangedPx))
        lastChange = visualClock()
        var nextPoll = 0.0
        while !failed {
            if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
            let now = visualClock()
            var wake = min(deadline, now + 0.02)
            if let quietMs {
                let settled = lastChange + Double(quietMs) / 1000
                if image != nil && (receiving || capturedAt >= settled) {
                    if now >= settled && settled <= deadline { return "# visual_quiet seq=\(history.stamp.seq)" }
                    wake = min(wake, settled)
                }
            } else if let (seq, rect, at) = match, at <= deadline {
                let r = rect.integral
                return "# visual_change seq=\(seq) rect=\(Int(r.minX)),\(Int(r.minY)),\(Int(r.width)),\(Int(r.height))"
            }
            if now >= deadline { return "visual wait timed out" }
            if !receiving, let poll, now >= nextPoll {
                nextPoll = now + 0.04
                condition.unlock()
                poll()
                condition.lock()
                continue
            }
            _ = condition.wait(until: Date(timeIntervalSinceNow: wake - now))
        }
        return "window stream unavailable"
    }
}

@available(macOS 14.0, *)
private final class WindowStream: NSObject, SCStreamOutput, SCStreamDelegate {
    let frames: VisualFrames
    let filter: SCContentFilter
    private var stream: SCStream?
    var lastUse = visualClock()
    var burstUntil = 0.0
    var waiting = false
    private var fps: Int
    private let queue: DispatchQueue
    private var polling = false
    private var retries = 0
    private(set) var exhausted = false

    init(_ window: SCWindow, waiting: Bool, burstUntil: Double, queue: DispatchQueue) {
        self.queue = queue
        self.waiting = waiting
        self.burstUntil = burstUntil
        fps = waiting ? 60 : (visualClock() < burstUntil ? 10 : 2)
        frames = VisualFrames(frame: window.frame)
        filter = SCContentFilter(desktopIndependentWindow: window)
    }

    static func configuration(_ filter: SCContentFilter, frame: CGRect, fps: Int) -> SCStreamConfiguration {
        let scale = max(1.0, Double(filter.pointPixelScale))
        let cfg = SCStreamConfiguration()
        cfg.width = Int((frame.width * scale).rounded())
        cfg.height = Int((frame.height * scale).rounded())
        cfg.ignoreShadowsSingleWindow = true
        cfg.showsCursor = false
        cfg.pixelFormat = kCVPixelFormatType_32BGRA
        cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(fps))
        return cfg
    }

    // Seed the same BGRA gate used by SCStream. Only one snapshot can be in
    // flight, including while a replacement stream is starting.
    func poll(prime: Bool = false) {
        guard waiting, !polling else { return }
        polling = true
        let cfg = Self.configuration(filter, frame: frames.frame, fps: fps)
        SCScreenshotManager.captureSampleBuffer(contentFilter: filter, configuration: cfg) { [weak self] sample, _ in
            self?.queue.async { [weak self] in
                guard let self, self.frames.isAvailable else { return }
                self.polling = false
                if self.waiting, let buffer = sample?.imageBuffer {
                    self.frames.receive(buffer, at: visualClock(), fromStream: false)
                }
                if prime { self.start() }
            }
        }
    }

    func start() {
        let cfg = Self.configuration(filter, frame: frames.frame, fps: fps)
        let stream = SCStream(filter: filter, configuration: cfg, delegate: self)
        self.stream = stream
        do {
            try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
            stream.startCapture { [weak self, weak stream] error in
                if let error, let stream { self?.stream(stream, didStopWithError: error) }
            }
        } catch { recover(stream, error: error) }
    }

    private func recover(_ stopped: SCStream, error: Error? = nil) {
        guard stream === stopped else { return }
        stream = nil
        if let error = error as NSError?,
           !error.domain.hasSuffix("SCStreamErrorDomain") || ![-3821, -3808].contains(error.code) {
            frames.stop()
            return
        }
        frames.interrupted()
        let delays = [0.05, 0.15, 0.45]
        guard retries < delays.count else { exhausted = true; return }
        let delay = delays[retries]
        retries += 1
        queue.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self, self.frames.isAvailable else { return }
            self.start()
        }
    }

    func updateCadence() {
        // Active waits need finer resolution than the post-input burst.
        let desired = waiting ? 60 : (visualClock() < burstUntil ? 10 : 2)
        guard fps != desired else { return }
        fps = desired
        guard let stream else { return }
        stream.updateConfiguration(Self.configuration(filter, frame: frames.frame, fps: fps)) { [weak self, weak stream] error in
            if let error, let stream {
                self?.queue.async { [weak self] in
                    guard let self, self.stream === stream else { return }
                    stream.stopCapture(completionHandler: nil)
                    self.recover(stream, error: error)
                }
            }
        }
    }

    func close(stopping: DispatchGroup? = nil) {
        frames.stop()
        if let stream {
            self.stream = nil
            stopping?.enter()
            stream.stopCapture { _ in stopping?.leave() }
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        queue.async { [weak self] in self?.recover(stream, error: error) }
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard self.stream === stream,
              let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]],
              let raw = attachments.first?[.status] as? Int,
              let status = SCFrameStatus(rawValue: raw) else { return }
        switch status {
        case .complete, .started:
            if let buffer = sample.imageBuffer {
                retries = 0
                frames.receive(buffer, at: visualClock())
            }
        case .idle: break
        case .blank, .suspended: frames.interrupted()
        case .stopped: recover(stream)
        @unknown default: frames.stop()
        }
    }
}

@available(macOS 14.0, *)
final class WindowStreamPool {
    static let shared = WindowStreamPool()
    private struct Key: Hashable {
        let pid: pid_t
        let id: CGWindowID
    }
    private let queue = DispatchQueue(label: "fmu.window.streams", qos: .userInitiated)
    private var entries: [Key: WindowStream] = [:]

    private var bursts: [Key: Double] = [:]

    func shutdown() {
        let stopping = DispatchGroup()
        queue.sync {
            for entry in entries.values { entry.close(stopping: stopping) }
            entries.removeAll()
        }
        _ = stopping.wait(timeout: .now() + 0.25)
    }

    private func expire(_ key: Key, _ entry: WindowStream, after delay: Double = 30) {
        queue.asyncAfter(deadline: .now() + delay) { [weak self, weak entry] in
            guard let self, let entry, self.entries[key] === entry else { return }
            let remaining = 30 - (visualClock() - entry.lastUse)
            if entry.waiting || remaining > 0 {
                self.expire(key, entry, after: entry.waiting ? 30 : remaining)
            } else {
                self.entries.removeValue(forKey: key)?.close()
            }
        }
    }

    private func existing(_ key: Key, frame: CGRect) -> WindowStream? {
        guard let entry = entries[key] else { return nil }
        guard entry.frames.frame == frame, entry.frames.isAvailable, !entry.exhausted || entry.waiting else {
            entries.removeValue(forKey: key)?.close()
            return nil
        }
        entry.lastUse = visualClock()
        return entry
    }

    @discardableResult
    func start(_ window: SCWindow, waiting: Bool = false) -> VisualFrames? {
        guard let pid = window.owningApplication?.processID else { return nil }
        let key = Key(pid: pid, id: window.windowID)
        return queue.sync {
            if let entry = existing(key, frame: window.frame) {
                if waiting { entry.waiting = true; entry.updateCadence() }
                return entry.frames
            }
            if entries.count >= 4,
               let oldest = entries.filter({ !$0.value.waiting }).min(by: { $0.value.lastUse < $1.value.lastUse }) {
                entries.removeValue(forKey: oldest.key)?.close()
            }
            let entry = WindowStream(window, waiting: waiting, burstUntil: bursts[key] ?? 0, queue: queue)
            entries[key] = entry
            if waiting { entry.poll(prime: true) } else { entry.start() }
            expire(key, entry)
            return entry.frames
        }
    }

    func latestFrame(pid: pid_t, windowID: CGWindowID, frame: CGRect, generation: UInt64,
                     maxAgeMs: Int = 250) -> WindowCapture? {
        let frames = queue.sync { existing(Key(pid: pid, id: windowID), frame: frame)?.frames }
        return frames?.latestFrame(generation: generation, windowID: windowID, maxAgeMs: maxAgeMs)
    }

    func didMutate(pid: pid_t, windowID: CGWindowID) {
        let key = Key(pid: pid, id: windowID)
        queue.sync {
            let now = visualClock()
            let until = now + 1.5
            bursts[key] = until
            if let entry = entries[key] {
                entry.frames.invalidate()
                entry.lastUse = now
                entry.burstUntil = until
                entry.updateCadence()
            }
            queue.asyncAfter(deadline: .now() + 1.5) {
                guard self.bursts[key] == until else { return }
                self.bursts[key] = nil
                self.entries[key]?.updateCadence()
            }
        }
    }

    func wait(pid: pid_t, windowID: CGWindowID, frame: CGRect, step: StepSpec, clip: WindowClip?,
              deadline: Double, discovery: Task<SCShareableContent?, Never>? = nil) -> String {
        let key = Key(pid: pid, id: windowID)
        let region = clip?.rect(in: CGRect(origin: .zero, size: frame.size))
        if region?.isEmpty == true { return "invalid or empty window clip" }
        guard deadline > visualClock() else { return "visual wait timed out" }
        let warm = queue.sync { () -> VisualFrames? in
            guard let entry = existing(key, frame: frame) else { return nil }
            entry.waiting = true
            entry.updateCadence()
            return entry.frames
        }
        var frames = warm
        if frames == nil {
            let ready = DispatchSemaphore(value: 0)
            var selected: SCWindow?
            Task {
                let content = await (discovery ?? discoverWindows()).value
                selected = content?.windows.first { $0.windowID == windowID && $0.owningApplication?.processID == pid }
                ready.signal()
            }
            while ready.wait(timeout: .now() + 0.02) != .success {
                if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
                if visualClock() >= deadline { return "visual wait timed out" }
            }
            if let selected, selected.frame == frame { frames = start(selected, waiting: true) }
        }
        guard let frames else { return "window stream unavailable" }
        defer {
            queue.sync {
                if let entry = entries[key], entry.frames === frames {
                    entry.waiting = false
                    entry.lastUse = visualClock()
                    entry.updateCadence()
                }
            }
        }
        let quiet = step.effectiveOp == "waitForVisualQuiet" ? (step.quietMs ?? 180) : nil
        return frames.wait(clip: region, minChangedPx: step.minChangedPx ?? 1, quietMs: quiet, until: deadline) {
            self.queue.async { self.entries[key]?.poll() }
        }
    }
}

// Window selection metadata is accessed by the serialized request thread.
@available(macOS 14.0, *)
private var cachedWindow: (window: SCWindow, expires: DispatchTime)?

@available(macOS 14.0, *)
private func discoverWindows() -> Task<SCShareableContent?, Never> {
    Task(priority: .userInitiated) {
        // AX-only app discovery skips Quartz. Initialize the display connection
        // before ScreenCaptureKit constructs a desktop-independent filter.
        _ = CGMainDisplayID()
        return try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
    }
}

func captureAppWindowCGImage(
    app: TargetApp,
    generation: UInt64,
    requireExactWindow: Bool = false,
    useStream: Bool = true,
    resolvedFrame: CGRect? = nil,
    permitted: Bool = CGPreflightScreenCaptureAccess(),
    discovery: Task<SCShareableContent?, Never>? = nil
) -> WindowCapture? {
    if MenuBarController.shared.checkStopped() {
        return nil
    }
    if requireExactWindow && app.windowID == kCGNullWindowID {
        return nil
    }
    if #available(macOS 14.0, *), permitted {
        if useStream, let frame = resolvedFrame,
           let capture = WindowStreamPool.shared.latestFrame(pid: app.pid, windowID: app.windowID,
                                                              frame: frame, generation: generation) {
            return capture
        }
        var cached: SCWindow?
        if let entry = cachedWindow, DispatchTime.now() < entry.expires,
           entry.window.windowID == app.windowID, entry.window.owningApplication?.processID == app.pid,
           entry.window.frame == (resolvedFrame ?? quartzWindowInfo(pid: app.pid, windowID: app.windowID).bounds) {
            cached = entry.window
        } else {
            cachedWindow = nil
        }
        let maxAttempts = (requireExactWindow ? 2 : 3) + (cached == nil ? 0 : 1)
        for attempt in 0..<maxAttempts {
            if MenuBarController.shared.checkStopped() {
                return nil
            }
            var cgImage: CGImage?
            let reuse = cached
            var selectedWindow: SCWindow?
            let sem = DispatchSemaphore(value: 0)
            let task = Task {
                defer { sem.signal() }
                let chosenWin: SCWindow
                if let reuse {
                    chosenWin = reuse
                } else {
                    let lookup = attempt == 0 ? discovery : nil
                    guard let content = await (lookup ?? discoverWindows()).value else { return }
                    let candidates = content.windows.compactMap { w -> CaptureWindowCandidate? in
                        guard let pid = w.owningApplication?.processID, pid == app.pid else { return nil }
                        return CaptureWindowCandidate(windowID: w.windowID, pid: pid, frame: w.frame, isOnScreen: w.isOnScreen)
                    }
                    guard let selected = selectCaptureWindowCandidate(
                        windows: candidates, targetPid: app.pid, targetWindowID: app.windowID,
                        requireExactWindow: requireExactWindow
                    ), let match = content.windows.first(where: { $0.windowID == selected.windowID }) else { return }
                    chosenWin = match
                }
                guard !Task.isCancelled else { return }
                selectedWindow = chosenWin
                let filter = SCContentFilter(desktopIndependentWindow: chosenWin)
                let cfg = WindowStream.configuration(filter, frame: chosenWin.frame, fps: 2)
                cgImage = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
            }
            let completed = sem.wait(timeout: .now() + 1.5) == .success
            if !completed { task.cancel() }
            if MenuBarController.shared.checkStopped() { return nil }
            if completed, let img = cgImage, let window = selectedWindow {
                if reuse == nil { cachedWindow = (window, .now() + .milliseconds(1500)) }
                // Never replace the first screenshot with a later stream frame.
                // Exact click probes don't need a stream at all.
                if useStream, window.isOnScreen {
                    DispatchQueue.global(qos: .userInitiated).async {
                        WindowStreamPool.shared.start(window)
                    }
                }
                let token = SnapshotToken(windowId: window.windowID, frame: window.frame, generation: generation)
                return WindowCapture(image: img, token: token)
            }
            cachedWindow = nil
            if reuse != nil {
                cached = nil
                continue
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
    capture: WindowCapture?
) -> (path: String?, w: Int, h: Int, error: String?) {
    if MenuBarController.shared.checkStopped() {
        return (nil, 0, 0, userStoppedErrorMessage)
    }
    guard let cap = capture else {
        if !CGPreflightScreenCaptureAccess() {
            return (nil, 0, 0, "Screen Recording permission not granted. Check System Settings > Privacy & Security > Screen & System Audio Recording, verify the app macOS identifies and allow it only if trusted, then restart the host or run fmu --reset")
        }
        return (nil, 0, 0, "could not capture window image for app \"\(app.name)\" (pid=\(app.pid))")
    }
    let img = onAnnotationMain { FMUAnnotationController.shared.screenshot(cap, pid: app.pid) }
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
        return (nil, 0, 0, "failed to encode PNG for app \"\(app.name)\"")
    }
    do {
        try pngData.write(to: destUrl, options: .atomic)
        return (destUrl.path, img.width, img.height, nil)
    } catch {
        return (nil, 0, 0, "failed to write screenshot to \(destUrl.path): \(error.localizedDescription)")
    }
}

private func ocrBox(_ n: NodeRecord) -> CGRect {
    CGRect(x: n.x, y: n.y, width: n.w, height: n.h)
}

private func ocrLine(_ n: NodeRecord) -> String {
    "@ocr text \"\(n.label)\" (\(n.x + n.w / 2),\(n.y + n.h / 2)) [\(n.uid)]"
}

private func ocrRegion(_ capture: WindowCapture, previous: OCRSnapshot) -> CGRect? {
    let frame = capture.token.frame
    guard capture.cropFrame == nil, previous.token.windowId == capture.token.windowId,
          previous.token.frame == frame, let stamp = previous.stamp,
          let dirty = capture.history?.accumulatedDirtyRect(since: stamp),
          dirty.width * dirty.height < frame.width * frame.height * 0.4 else { return nil }
    if dirty.isNull { return .null }
    var region = dirty.offsetBy(dx: frame.minX, dy: frame.minY).insetBy(dx: -24, dy: -24)
    // A changed digit may be at the end of a long label. Include complete
    // intersecting words so Vision never replaces a label with a suffix.
    var before: CGRect
    repeat {
        before = region
        for node in previous.records where region.intersects(ocrBox(node)) {
            region = region.union(ocrBox(node).insetBy(dx: -4, dy: -4))
        }
    } while region != before
    return region.intersection(frame)
}

private func recognizeWindow(_ capture: WindowCapture, previous: OCRSnapshot?, accurate: Bool) -> OCRSnapshot {
    let frame = capture.token.frame
    var input = capture
    var records = [NodeRecord]()
    var replaced = [NodeRecord]()
    var next = 1
    if let previous, let region = ocrRegion(capture, previous: previous) {
        if region.isNull {
            var result = OCRSnapshot(token: capture.token, records: previous.records)
            result.nextUID = previous.nextUID
            result.cropRatio = 0
            result.stamp = capture.history?.stamp
            return result
        }
        let clip = WindowClip(x: region.minX - frame.minX, y: region.minY - frame.minY,
                              w: region.width, h: region.height)
        if let crop = capture.cropped(to: clip) {
            input = crop
            next = previous.nextUID
            for old in previous.records {
                if crop.imageFrame.intersects(ocrBox(old)) { replaced.append(old) }
                else { records.append(old) }
            }
        }
    }
    for hit in recognizeTextWithFallback(input.image, preferAccurate: accurate) {
        let box = mapVisionBoxToWindowRect(bbox: hit.box, winFrame: input.imageFrame)
        let rect = CGRect(x: box.x, y: box.y, width: box.w, height: box.h)
        let uid: String
        if let index = replaced.firstIndex(where: { ocrBox($0).intersects(rect) }) {
            uid = replaced.remove(at: index).uid
        } else {
            uid = "@o\(next)"
            next += 1
        }
        records.append(NodeRecord(uid: uid, structKey: "ocr|\(uid.dropFirst(2))|\(hit.text)",
                                  role: "ocr", label: hit.text, value: "", enabled: true,
                                  x: box.x, y: box.y, w: box.w, h: box.h))
    }
    if input.cropFrame != nil && capture.cropFrame == nil {
        records.sort { ($0.y, $0.x) < ($1.y, $1.x) }
    }
    var result = OCRSnapshot(token: capture.token, records: records)
    result.nextUID = next
    result.stamp = capture.history?.stamp
    result.cropRatio = Double(input.image.width * input.image.height) / Double(capture.image.width * capture.image.height)
    return result
}

private func ocrDelta(from old: OCRSnapshot, to current: OCRSnapshot) -> [String] {
    var lines = [String]()
    for node in old.records where current.byUid[node.uid] == nil {
        lines.append("- " + ocrLine(node))
    }
    for node in current.records {
        if let prior = old.byUid[node.uid]?.first {
            if prior != node { lines.append("~ " + ocrLine(node)) }
        } else {
            lines.append("+ " + ocrLine(node))
        }
    }
    return lines
}

// Both sources use the same tightly packed sRGB pixels. AppKit repaints
// inactive title bars independently of the underlying window content.
private func windowPixelDigest(_ image: CGImage, frame: CGRect, titled: Bool) -> WindowPixels? {
    let stride = image.width * 4
    guard let space = CGColorSpace(name: CGColorSpace.sRGB),
          let context = CGContext(data: nil, width: image.width, height: image.height,
                                  bitsPerComponent: 8, bytesPerRow: stride, space: space,
                                  bitmapInfo: CGBitmapInfo.byteOrder32Little.rawValue |
                                      CGImageAlphaInfo.premultipliedFirst.rawValue),
          let pixels = context.data else { return nil }
    context.setBlendMode(.copy)
    context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
    let top = titled ? frame.height - NSWindow.contentRect(forFrameRect: frame, styleMask: .titled).height : 0
    let rows = Int((top * CGFloat(image.height) / frame.height).rounded())
    guard rows >= 0 && rows < image.height else { return nil }
    func digest(_ start: Int, _ count: Int) -> Data {
        let bytes = Data(bytesNoCopy: pixels + start * stride, count: count * stride, deallocator: .none)
        return Data(SHA256.hash(data: bytes))
    }
    return withExtendedLifetime(context) {
        WindowPixels(content: digest(rows, image.height - rows), title: digest(0, rows), top: top)
    }
}

extension WindowCapture {
    func pixels(nodes: [NodeRecord], title: String) -> WindowPixels? {
        let titled = nodes.contains { isWindowChromeNode($0, winFrame: token.frame, winTitle: title) }
        return windowPixelDigest(image, frame: token.frame, titled: titled)
    }

    func revalidated(_ snapshot: OCRSnapshot, generation: UInt64) -> OCRSnapshot? {
        guard history == nil, token.windowId == snapshot.token.windowId,
              token.boundsHash == snapshot.token.boundsHash, let digest = snapshot.pixelDigest,
              let current = windowPixelDigest(image, frame: token.frame, titled: digest.top > 0),
              current.content == digest.content else { return nil }
        let verified = SnapshotToken(windowId: token.windowId, frame: token.frame, generation: generation)
        var checked = OCRSnapshot(token: verified, records: snapshot.records)
        checked.pixelDigest = current
        return checked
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
    capture: WindowCapture?,
    fallbackNodes: [NodeRecord] = [],
    baselineKey: String? = nil,
    previous: OCRSnapshot? = nil,
    mode: OCRMode = .auto,
    emitDiffSummary: Bool = false,
    preferAccurate: Bool = false
) -> (lines: [String], liveTexts: [String], snapshot: OCRSnapshot?, disconnectReason: String?) {
    let winFrame = capture?.token.frame ?? .zero
    let continuityApp = isContinuityStreamApp(app)
    let prior = mode != .full && baselineKey != nil && previous?.baselineKey == baselineKey ? previous : nil
    var snapshot = capture.map { recognizeWindow($0, previous: prior, accurate: continuityApp || preferAccurate) }
    snapshot?.baselineKey = baselineKey
    let ocrRecords = snapshot?.records ?? []
    let ocrLines = ocrRecords.map(ocrLine)
    let liveTexts = ocrRecords.map(\.label)
    let disconnectReason = continuityApp ? continuityOverlayStatusReason(from: liveTexts) : nil
    if ocrLines.isEmpty && (snapshot?.cropRatio == 1 || snapshot == nil) {
        let fallback = axTextFallback(nodes: fallbackNodes, captured: capture != nil, permitted: CGPreflightScreenCaptureAccess())
        return (fallback, [], snapshot, nil)
    }
    let winTag = winFrame.width > 0
        ? " win=(\(Int(winFrame.origin.x)),\(Int(winFrame.origin.y)),\(Int(winFrame.width)),\(Int(winFrame.height)))" + (capture?.clipHeader ?? "")
        : ""
    var prefixLines: [String] = []
    if let reason = disconnectReason {
        prefixLines.append("# continuity_status=disconnected reason=\"\(reason)\"")
    }
    var bodyLines: [String]
    // Explicit reads of a static window still return its labels in auto mode.
    if let prior, let snapshot, snapshot.cropRatio < 1, let baselineKey,
       snapshot.cropRatio > 0 || mode == .delta || emitDiffSummary {
        EngineState.shared.lastOCRSummaryTexts[baselineKey] = liveTexts
        let delta = ocrDelta(from: prior, to: snapshot)
        let label = delta.isEmpty ? "unchanged" : "delta"
        bodyLines = ["[ocr: \(label) (\(ocrRecords.count) text blocks)\(winTag)]"] + delta
    } else if emitDiffSummary, mode != .full, let bKey = baselineKey, !liveTexts.isEmpty {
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
    return (prefixLines + bodyLines, liveTexts, snapshot, disconnectReason)
}

// MARK: - AX Blind-Spot & OCR Recovery

// The cache key scopes a generation to a PID, window and title. AX and
// ScreenCaptureKit both report points; keep all four integral components so
// even negative monitor origins compare exactly without hash collisions.
struct SnapshotToken: Equatable {
    let windowId: CGWindowID
    let boundsHash: SIMD4<Int>
    let generation: UInt64

    init(windowId: CGWindowID, frame: CGRect, generation: UInt64) {
        self.windowId = windowId
        boundsHash = SIMD4(Int(frame.origin.x), Int(frame.origin.y), Int(frame.width), Int(frame.height))
        self.generation = generation
    }

    var frame: CGRect {
        CGRect(x: boundsHash.x, y: boundsHash.y, width: boundsHash.z, height: boundsHash.w)
    }

    func rejection(at live: LiveWindow, expectedTitle: String, point: CGPoint? = nil) -> String? {
        guard live.alive else { return "app_not_alive" }
        guard windowId != kCGNullWindowID, live.token.windowId == windowId else { return "window_identity_changed" }
        guard !windowTitleChanged(expected: expectedTitle, live: live.title) else { return "window_title_changed" }
        guard live.token.frame.width > 40, live.token.frame.height > 40 else { return "window_unavailable" }
        if self != live.token {
            return boundsHash != live.token.boundsHash ? "window_frame_changed" : "snapshot_generation_changed"
        }
        if let point, !frame.insetBy(dx: -2, dy: -2).contains(point) { return "target_out_of_bounds" }
        return nil
    }
}

typealias LiveWindow = (token: SnapshotToken, title: String, alive: Bool)

// Changes are in window-relative points. Only a contiguous history from
// the same stream can justify keeping labels from a previous OCR read.
struct FrameStamp: Equatable {
    let stream: UUID
    let seq: Int
}

struct FrameHistory {
    var stamp = FrameStamp(stream: UUID(), seq: 0)
    private var changes: [CGRect] = []

    mutating func advance(_ change: CGRect) {
        stamp = FrameStamp(stream: stamp.stream, seq: stamp.seq + 1)
        changes.append(change)
        if changes.count > 64 { changes.removeFirst() }
    }

    func accumulatedDirtyRect(since old: FrameStamp) -> CGRect? {
        let count = stamp.seq - old.seq
        guard stamp.stream == old.stream, (0...changes.count).contains(count) else { return nil }
        return changes.suffix(count).reduce(CGRect.null) { $0.union($1) }
    }
}

struct WindowCapture {
    var history: FrameHistory? = nil
    let image: CGImage
    let token: SnapshotToken
    var cropFrame: CGRect?
    var imageFrame: CGRect { cropFrame ?? token.frame }

    var clipHeader: String {
        guard let rect = cropFrame else { return "" }
        return " clip=\(rect.minX - token.frame.minX),\(rect.minY - token.frame.minY),\(rect.width),\(rect.height)"
    }

    func cropped(to clip: WindowClip?) -> WindowCapture? {
        guard let clip else { return self }
        let frame = token.frame
        let rect = clip.rect(in: frame)
        guard !rect.isEmpty else { return nil }
        let sx = CGFloat(image.width) / frame.width, sy = CGFloat(image.height) / frame.height
        let pixels = rect.offsetBy(dx: -frame.minX, dy: -frame.minY)
            .applying(CGAffineTransform(scaleX: sx, y: sy)).integral
        guard let cropped = image.cropping(to: pixels) else { return nil }
        let mapped = pixels.applying(CGAffineTransform(scaleX: 1 / sx, y: 1 / sy))
            .offsetBy(dx: frame.minX, dy: frame.minY)
        return WindowCapture(image: cropped, token: token, cropFrame: mapped)
    }
}

struct AXSnapshot {
    let token: SnapshotToken
    let nodes: [NodeRecord]
    let elements: [AXUIElement]
    let prunedWebArea: Bool
    let visited: Int
    let truncated: Bool
    let indices: [String: Int]

    var traversalHeader: String { truncated ? " truncated=true visited=\(visited)" : "" }

    init(token: SnapshotToken, nodes: [NodeRecord], elements: [AXUIElement], prunedWebArea: Bool,
         visited: Int = 0, truncated: Bool = false) {
        self.visited = visited
        self.truncated = truncated
        self.token = token
        self.nodes = nodes
        self.elements = elements
        self.prunedWebArea = prunedWebArea
        indices = Dictionary(uniqueKeysWithValues: nodes.indices.map { (nodes[$0].uid, $0) })
    }
}

struct WindowPixels {
    let content, title: Data
    let top: CGFloat
}

struct OCRSnapshot {
    var pixelDigest: WindowPixels?
    var windowGeneration: UInt64?
    var stamp: FrameStamp?
    var baselineKey: String?
    var cropRatio: Double = 1
    var nextUID = 1
    let token: SnapshotToken
    let records: [NodeRecord]
    let byUid: [String: [NodeRecord]]
    let byLabel: [String: [NodeRecord]]

    init(token: SnapshotToken, records: [NodeRecord]) {
        self.token = token
        self.records = records
        byUid = Dictionary(grouping: records, by: \.uid)
        byLabel = Dictionary(grouping: records) { normalizeOCRLabel($0.label) }
    }
}

struct WindowSnapshots {
    var ax: AXSnapshot?
    var subtree: AXSnapshot?
    var ocr: OCRSnapshot?
    // Retain the provenance of published pixels, not the image itself.
    var pixels: SnapshotToken?
    var generation: UInt64 = 0

    func tree(containing uid: String) -> AXSnapshot? {
        if ax?.indices[uid] != nil { return ax }
        return subtree?.indices[uid] != nil ? subtree : nil
    }

    // A private recovery capture can invalidate published refs, but it must
    // never silently retarget an @oN to an unpublished block.
    mutating func observe(_ fresh: OCRSnapshot?, result: OCRTargetMatch?) {
        guard let prior = ocr, !prior.records.isEmpty else { return }
        guard let fresh else {
            if result != .stopped { generation &+= 1 }
            return
        }
        if case .stale? = result {
            generation &+= 1
        } else if prior.token != fresh.token || prior.records.count != fresh.records.count ||
            !zip(prior.records, fresh.records).allSatisfy({ old, new in
                normalizeOCRLabel(old.label) == normalizeOCRLabel(new.label) &&
                abs(old.x - new.x) <= 4 && abs(old.y - new.y) <= 4 &&
                abs(old.w - new.w) <= 4 && abs(old.h - new.h) <= 4
            }) {
            generation &+= 1
        }
    }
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

enum AXSurfaceCoverage: Equatable {
    case healthy
    case axPermissionDenied
    case prunedBrowserWebArea
    case continuityStream
    case axBlind(reason: String, chromeNodeCount: Int, contentNodeCount: Int)
}

enum OCRTargetMatch: Equatable {
    case stopped
    case stale(String)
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
func resolvedWindowID(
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

extension StepSpec {
    func matchIndex(in nodes: [NodeRecord], frame: CGRect, title: String) -> Int? {
        guard let rawName = effectiveName?.lowercased() else { return nil }
        let roleFilter = role?.lowercased()
        let candidates = rawName.split(separator: "|").map { String($0).trimmingCharacters(in: .whitespaces) }
        let preferredRoles: Set<String>?
        if roleFilter != nil {
            preferredRoles = nil
        } else if effectiveOp == "set" {
            preferredRoles = ["textfield", "textarea", "searchfield", "combobox"]
        } else if effectiveOp == "click" {
            preferredRoles = [
                "button", "link", "menuitem", "tab", "checkbox", "radiobutton",
                "popupbutton", "switch", "disclosuretriangle", "row", "cell",
                "textfield", "textarea", "searchfield", "combobox"
            ]
        } else {
            preferredRoles = nil
        }
        return matchAXNodeIndex(nodes: nodes, candidates: candidates, roleFilter: roleFilter,
                                preferredRoles: preferredRoles, winFrame: frame, winTitle: title)
    }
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

// Explicit references, Mirroring names and automatic blind-spot recovery
// all pass through the same live check, including after slow Vision work.
func resolveOCRTarget(
    snapshot: () -> OCRSnapshot?,
    uid: String?,
    name: String?,
    allowSubstring: Bool = false,
    expectedTitle: String,
    isStopped: () -> Bool,
    readLive: () -> LiveWindow
) -> OCRTargetMatch {
    if isStopped() { return .stopped }
    let captured = snapshot()
    if isStopped() { return .stopped }
    guard let snapshot = captured, !snapshot.records.isEmpty else {
        return uid == nil ? .notFound : .stale("no_ocr_snapshot")
    }
    let live = readLive()
    if isStopped() { return .stopped }
    if let reason = snapshot.token.rejection(at: live, expectedTitle: expectedTitle) {
        return .stale(reason == "snapshot_generation_changed" ? "mutated_since_ocr" : reason)
    }

    func unique(_ query: String, _ matches: [NodeRecord]) -> OCRTargetMatch {
        guard let rec = matches.first else { return .notFound }
        guard matches.count == 1 else { return .ambiguous(query: query, matches: matches) }
        let point = CGPoint(x: rec.x + rec.w / 2, y: rec.y + rec.h / 2)
        return live.token.frame.insetBy(dx: -2, dy: -2).contains(point) ? .matched(rec) : .outOfBounds(rec)
    }
    if let uid { return unique(uid, snapshot.byUid[uid] ?? []) }
    let candidates = (name ?? "").split(separator: "|")
        .map { normalizeOCRLabel(String($0)) }.filter { !$0.isEmpty }
    var seen = Set<String>()
    let exact = candidates.filter { seen.insert($0).inserted }.flatMap { snapshot.byLabel[$0] ?? [] }
    if allowSubstring && exact.isEmpty {
        for candidate in candidates {
            let matches = snapshot.records.filter { normalizeOCRLabel($0.label).contains(candidate) }
            if !matches.isEmpty { return unique(candidate, matches) }
        }
    }
    return unique(candidates.joined(separator: "|"), exact)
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

var userStoppedErrorMessage: String {
    HeldInputGuard.shared.releaseAll()
    return "Error: [USER_STOPPED] User clicked Stop in the macOS menu bar. Do NOT retry or call fmu again; stop immediately and report to the user. (Click Resume on the fmu menu bar item or run 'fmu --resume' to re-enable.)" + HeldInputGuard.shared.receipt
}

let fmuPrefsPath: String = ProcessInfo.processInfo.environment["FMU_PREFS"]
    ?? (NSHomeDirectory() as NSString).appendingPathComponent(".fmu/prefs.json")

func loadFmuPrefs() -> [String: Any] {
    guard let data = FileManager.default.contents(atPath: fmuPrefsPath),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
    return obj
}

func saveFmuPrefs(_ updates: [String: Any]) {
    var prefs = loadFmuPrefs()
    for (k, v) in updates {
        if v is NSNull {
            prefs.removeValue(forKey: k)
        } else {
            prefs[k] = v
        }
    }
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
    case play, stop, target, monitor, expand, compact, dock, reset, close, closeTabs, shield, pin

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
        case .pin:
            path.move(to: pt(0.56, 0.88))
            path.line(to: pt(0.88, 0.56))
            path.move(to: pt(0.72, 0.72))
            path.line(to: pt(0.48, 0.48))
            path.move(to: pt(0.32, 0.62))
            path.line(to: pt(0.62, 0.32))
            path.move(to: pt(0.44, 0.44))
            path.line(to: pt(0.14, 0.14))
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

private enum HudFonts {
    static let bold115 = NSFont.systemFont(ofSize: 11.5, weight: .bold)
    static let semibold115 = NSFont.systemFont(ofSize: 11.5, weight: .semibold)
    static let medium115 = NSFont.systemFont(ofSize: 11.5, weight: .medium)
    static let bold11 = NSFont.systemFont(ofSize: 11.0, weight: .bold)
    static let medium11 = NSFont.systemFont(ofSize: 11.0, weight: .medium)
    static let bold105 = NSFont.systemFont(ofSize: 10.5, weight: .bold)
    static let semibold105 = NSFont.systemFont(ofSize: 10.5, weight: .semibold)
    static let annotationDigits = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .bold)
    static let monoDigits10 = NSFont.monospacedDigitSystemFont(ofSize: 10.0, weight: .medium)
    static let bold95 = NSFont.systemFont(ofSize: 9.5, weight: .bold)
    static let semibold95 = NSFont.systemFont(ofSize: 9.5, weight: .semibold)
    static let medium95 = NSFont.systemFont(ofSize: 9.5, weight: .medium)
    static let liveBadgeFont = NSFont.monospacedDigitSystemFont(ofSize: 8.5, weight: .bold)
    static let liveInFlightColor = NSColor(calibratedRed: 0.35, green: 1.0, blue: 0.55, alpha: 1.0)
    static let liveHoldColor = NSColor(calibratedWhite: 0.88, alpha: 0.92)
    static let liveInFlightStr = NSAttributedString(
        string: "LIVE",
        attributes: [.font: liveBadgeFont, .foregroundColor: liveInFlightColor]
    )
    static let liveHoldStr = NSAttributedString(
        string: "LIVE HOLD",
        attributes: [.font: liveBadgeFont, .foregroundColor: liveHoldColor]
    )
    static let idleLastFrameColor = NSColor(calibratedWhite: 0.74, alpha: 0.88)
    static let idleLastFrameStr = NSAttributedString(
        string: "IDLE — LAST FRAME",
        attributes: [.font: liveBadgeFont, .foregroundColor: idleLastFrameColor]
    )
    static let liveInFlightSize: NSSize = liveInFlightStr.size()
    static let liveHoldSize: NSSize = liveHoldStr.size()
    static let idleLastFrameSize: NSSize = idleLastFrameStr.size()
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

private struct AnnotationMark {
    let id: String
    let owner: String
    let app: String
    let pid: pid_t
    let windowID: CGWindowID
    let spec: AnnotationSpec
    let preview: Bool
    let includeInCapture: Bool
    let expires: Double
    var frame: CGRect
    var box: CGRect

    mutating func follow(_ next: CGRect) {
        if let rx = spec.target.rx, let ry = spec.target.ry {
            let point = resolveRelativePoint(frame: next, rx: rx, ry: ry)
            box.origin = CGPoint(x: point.x - 10, y: point.y - 10)
        } else {
            box = box.offsetBy(dx: next.minX - frame.minX, dy: next.minY - frame.minY)
        }
        frame = next
    }

    func draw(in viewport: CGRect) {
        let rect = box.offsetBy(dx: -viewport.minX, dy: -viewport.minY)
        let rgb = spec.rgb!
        let color = NSColor(srgbRed: CGFloat(rgb >> 16) / 255, green: CGFloat(rgb >> 8 & 255) / 255,
                            blue: CGFloat(rgb & 255) / 255, alpha: 1)
        color.setStroke()
        let line: NSBezierPath
        switch spec.kind {
        case .circle:
            line = NSBezierPath(ovalIn: rect)
        case .arrow:
            line = NSBezierPath()
            let dx: CGFloat = rect.minX < 34 ? 1 : -1
            let dy: CGFloat = rect.minY < 34 ? 1 : -1
            let tip = CGPoint(x: dx > 0 ? rect.maxX + 2 : rect.minX - 2,
                              y: dy > 0 ? rect.maxY + 2 : rect.minY - 2)
            line.move(to: CGPoint(x: tip.x + dx * 30, y: tip.y + dy * 30))
            line.line(to: tip)
            line.line(to: CGPoint(x: tip.x + dx * 12, y: tip.y))
            line.move(to: tip)
            line.line(to: CGPoint(x: tip.x, y: tip.y + dy * 12))
        case .label:
            line = NSBezierPath()
        default:
            line = NSBezierPath(roundedRect: rect, xRadius: 6, yRadius: 6)
        }
        line.lineWidth = spec.kind == .arrow ? 2 : 1
        line.stroke()
        let text = cleanDisplayText(String((spec.text ?? "").prefix(120)))
        guard !text.isEmpty || spec.step != nil else { return }
        let caption = NSAttributedString(string: text, attributes: [
            .font: HudFonts.semibold115, .foregroundColor: NSColor(srgbRed: 12/255, green: 23/255, blue: 32/255, alpha: 1)
        ])
        let badge: CGFloat = spec.step == nil ? 0 : 24
        let extra: CGFloat = spec.kind == .card ? 20 : 0
        let width = min(viewport.width, badge + (text.isEmpty ? 0 : min(320, ceil(caption.size().width) + 16 + extra)))
        let height: CGFloat = spec.kind == .card ? 32 : 24
        let leading = rect.width >= 200 && rect.width > width + 80 ? rect.maxX - width : rect.minX
        let x = max(0, min(leading, viewport.width - width))
        let y = rect.minY >= height + 4 ? rect.minY - height - 4 : min(viewport.height - height, rect.maxY + 4)
        let tag = CGRect(x: x, y: y, width: width, height: height)
        let bg = NSBezierPath(roundedRect: tag, xRadius: 6, yRadius: 6)
        NSColor(srgbRed: 247/255, green: 250/255, blue: 252/255, alpha: 1).setFill()
        bg.fill()
        bg.lineWidth = 1
        bg.stroke()
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        bg.addClip()
        if let step = spec.step {
            color.setFill()
            CGRect(x: x, y: y, width: badge, height: height).fill()
            let number = NSAttributedString(string: String(step), attributes: [
                .font: HudFonts.annotationDigits, .foregroundColor: NSColor.white
            ])
            number.draw(at: CGPoint(x: x + (badge - number.size().width)/2, y: tag.midY - number.size().height/2))
        }
        if spec.kind == .card {
            FMUIcon.target.draw(in: CGRect(x: x + badge + 8, y: tag.midY - 7, width: 14, height: 14), color: color)
        }
        if !text.isEmpty {
            caption.draw(at: CGPoint(x: x + badge + 8 + extra, y: tag.midY - caption.size().height/2))
        }
    }
}

private final class AnnotationView: NSView {
    var viewport = CGRect.zero
    var marks: [AnnotationMark] = []
    override var isFlipped: Bool { true }
    override func draw(_ dirtyRect: NSRect) {
        NSGraphicsContext.current?.cgContext.clear(dirtyRect)
        for mark in marks { mark.draw(in: viewport) }
    }
}

// AppKit, text measurement and mark lifetime all run on the main thread.
// Never acquire EngineState.lock here (a caller can hold it during rendering).
private final class FMUAnnotationController {
    static let shared = FMUAnnotationController()
    private(set) var marks: [AnnotationMark] = []
    private(set) var panels: [FMUHudPanel] = []
    private(set) var timer: Timer?
    private var escapeMonitor: Any?
    private var displayObserver: NSObjectProtocol?

    func clear(owner: String? = nil, app: String? = nil, ids: [String]? = nil) -> Int {
        let before = marks.count
        marks.removeAll { m in
            (owner == nil || m.owner == owner) && (app == nil || m.app == app?.lowercased())
                && (ids == nil || ids!.contains(m.id))
        }
        if before != marks.count { paint() }
        return before - marks.count
    }

    func show(_ batch: [AnnotationMark], owner: String, window: CGWindowID, preview: Bool) {
        let ids = Set(batch.map(\.id))
        marks.removeAll { $0.owner == owner && $0.windowID == window &&
            (ids.contains($0.id) || (preview && $0.preview)) }
        marks.append(contentsOf: batch)
        if !marks.isEmpty && timer == nil {
            escapeMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { event in
                if event.keyCode == 53 { _ = Self.shared.clear() }
            }
            displayObserver = NotificationCenter.default.addObserver(
                forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
            ) { _ in Self.shared.paint() }
            let tracker = Timer(timeInterval: 0.125, repeats: true) { _ in Self.shared.tick() }
            timer = tracker
            RunLoop.main.add(tracker, forMode: .common)
        }
        paint()
    }

    func tick() {
        if MenuBarController.shared.checkStopped() {
            _ = clear()
            return
        }
        let now = visualClock()
        var frames: [CGWindowID: CGRect] = [:]
        var changed = false
        for i in marks.indices {
            let mark = marks[i]
            if frames[mark.windowID] == nil {
                let info = quartzWindowInfo(pid: mark.pid, windowID: mark.windowID)
                frames[mark.windowID] = info.onscreen ? info.bounds ?? .null : .null
            }
            let frame = frames[mark.windowID]!
            if !frame.isNull && frame != mark.frame {
                marks[i].follow(frame)
                changed = true
            }
        }
        let count = marks.count
        marks.removeAll { $0.expires <= now || frames[$0.windowID]?.isNull == true }
        if changed || count != marks.count { paint() }
    }

    private func paint() {
        if marks.isEmpty {
            timer?.invalidate()
            timer = nil
            if let escapeMonitor { NSEvent.removeMonitor(escapeMonitor) }
            if let displayObserver { NotificationCenter.default.removeObserver(displayObserver) }
            escapeMonitor = nil
            displayObserver = nil
            for panel in panels { panel.orderOut(nil); (panel.contentView as? AnnotationView)?.marks = [] }
            return
        }
        let screens = NSScreen.screens
        let top = screens.first?.frame.maxY ?? 0
        while panels.count > screens.count { panels.removeLast().orderOut(nil) }
        for (index, screen) in screens.enumerated() {
            if index == panels.count {
                let panel = FMUHudPanel(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel],
                                        backing: .buffered, defer: false)
                panel.level = .statusBar
                panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
                panel.isFloatingPanel = true
                panel.becomesKeyOnlyIfNeeded = true
                panel.isOpaque = false
                panel.backgroundColor = .clear
                panel.hasShadow = false
                panel.hidesOnDeactivate = false
                panel.ignoresMouseEvents = true
                panel.sharingType = .none
                panel.contentView = AnnotationView(frame: CGRect(origin: .zero, size: screen.frame.size))
                panels.append(panel)
            }
            let panel = panels[index]
            if panel.frame != screen.frame { panel.setFrame(screen.frame, display: false) }
            let view = panel.contentView as! AnnotationView
            view.viewport = CGRect(x: screen.frame.minX, y: top - screen.frame.maxY,
                                   width: screen.frame.width, height: screen.frame.height)
            view.marks = marks.filter { view.viewport.intersects($0.box) }
            if view.marks.isEmpty { panel.orderOut(nil); continue }
            if !panel.isVisible { panel.orderFrontRegardless() }
            view.needsDisplay = true
            view.displayIfNeeded()
        }
    }

    // SCK captures a single application window. Composite only opted-in
    // marks on its exported screenshot, never into the OCR pixel cache.
    func screenshot(_ cap: WindowCapture, pid: pid_t) -> CGImage {
        let visible = marks.filter { $0.includeInCapture && $0.pid == pid && $0.windowID == cap.token.windowId }
        let image = cap.image
        guard !visible.isEmpty, let ctx = CGContext(data: nil, width: image.width, height: image.height,
            bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return image }
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        ctx.translateBy(x: 0, y: CGFloat(image.height))
        ctx.scaleBy(x: CGFloat(image.width) / cap.imageFrame.width, y: -CGFloat(image.height) / cap.imageFrame.height)
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: true)
        for mark in visible { mark.draw(in: cap.imageFrame) }
        return ctx.makeImage() ?? image
    }
}

private func onAnnotationMain<T>(_ fn: () -> T) -> T {
    Thread.isMainThread ? fn() : DispatchQueue.main.sync(execute: fn)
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
            .font: HudFonts.bold115,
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
                    .font: HudFonts.bold105,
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

struct SessionTabInfo {
    let key: String
    let label: String
    let active: Bool
    let selected: Bool
}

final class FMUHudView: NSView {
    var isPopoverMode: Bool = false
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
    var isPinnedLiveView: Bool = false
    var highlightActive: Bool = false
    var isHeadlessWeb: Bool = false
    var screenCaptureGranted: Bool = true
    var previewImage: CGImage?
    var coordRect: CGRect = CGRect(x: 0, y: 0, width: 1280, height: 800)
    var cursorPt: CGPoint?
    var cursorLabel: String = ""
    var agentLabel: String = ""
    var sessionTabs: [SessionTabInfo] = []
    var isHovered: Bool = false
    var isStopHovered: Bool = false
    var isCloseHovered: Bool = false
    var isHighlightHovered: Bool = false
    var isTogglePreviewHovered: Bool = false
    var isZoomHovered: Bool = false
    var isPinHovered: Bool = false
    var isPreviewHovered: Bool = false
    var hoveredSessionKey: String? = nil
    fileprivate var closeRect: NSRect = .zero
    fileprivate var highlightBtnRect: NSRect = .zero
    fileprivate var togglePreviewBtnRect: NSRect = .zero
    fileprivate var zoomBtnRect: NSRect = .zero
    fileprivate var pinBtnRect: NSRect = .zero
    fileprivate var stopBtnRect: NSRect = .zero
    fileprivate var previewStageRect: NSRect = .zero
    fileprivate var sessionTabRects: [(key: String, rect: NSRect)] = []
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
        let overStop = stopBtnRect.width > 0 && stopBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overHl = highlightBtnRect.width > 0 && highlightBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overToggle = togglePreviewBtnRect.width > 0 && togglePreviewBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overZoom = zoomBtnRect.width > 0 && zoomBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overPin = pinBtnRect.width > 0 && pinBtnRect.insetBy(dx: -2, dy: -2).contains(pt)
        let overPrev = showPreview && previewStageRect.width > 0 && previewStageRect.contains(pt)
        let overTab = sessionTabRects.first(where: { $0.rect.contains(pt) })?.key
        if overClose != isCloseHovered || overStop != isStopHovered || overHl != isHighlightHovered || overToggle != isTogglePreviewHovered || overZoom != isZoomHovered || overPin != isPinHovered || overPrev != isPreviewHovered || overTab != hoveredSessionKey || !isHovered {
            isHovered = true
            isCloseHovered = overClose
            isStopHovered = overStop
            isHighlightHovered = overHl
            isTogglePreviewHovered = overToggle
            isZoomHovered = overZoom
            isPinHovered = overPin
            isPreviewHovered = overPrev
            hoveredSessionKey = overTab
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
        isPinHovered = false
        isPreviewHovered = false
        hoveredSessionKey = nil
        NSCursor.arrow.set()
        needsDisplay = true
    }

    override func mouseDown(with event: NSEvent) {
        didDragHud = false
        if !isPopoverMode {
            dragStartMouseScreen = NSEvent.mouseLocation
            dragStartWinOrigin = window?.frame.origin
        }
    }

    override func mouseDragged(with event: NSEvent) {
        guard !isPopoverMode,
              let startMouse = dragStartMouseScreen,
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
        MenuBarController.shared.setCustomHudOrigin(newOrigin, persist: false)
    }

    override func mouseUp(with event: NSEvent) {
        let wasDrag = didDragHud
        dragStartMouseScreen = nil
        dragStartWinOrigin = nil
        didDragHud = false
        if wasDrag {
            if let origin = window?.frame.origin {
                MenuBarController.shared.setCustomHudOrigin(origin, persist: true)
            }
            return
        }

        let pt = convert(event.locationInWindow, from: nil)
        for tab in sessionTabRects where tab.rect.contains(pt) {
            MenuBarController.shared.selectSession(tab.key)
            return
        }
        if closeRect.width > 0 && closeRect.insetBy(dx: -4, dy: -4).contains(pt) {
            if isPopoverMode {
                MenuBarController.shared.setPopoverVisible(false)
            } else if state == "stopped" {
                MenuBarController.shared.dismissStoppedHud()
            } else {
                MenuBarController.shared.setLiveView(false)
            }
            return
        }
        if pinBtnRect.width > 0 && pinBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
            if isPopoverMode {
                MenuBarController.shared.pinFromPopover()
            } else {
                MenuBarController.shared.setLiveView(false)
            }
            return
        }
        if stopBtnRect.width > 0 && stopBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
            if state == "stopped" {
                MenuBarController.shared.triggerResume()
            } else {
                MenuBarController.shared.triggerStop(reason: "User clicked Stop in fmu preview")
            }
            return
        }
        if togglePreviewBtnRect.width > 0 && togglePreviewBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
            MenuBarController.shared.toggleLivePreview()
            return
        }
        if showPreview && zoomBtnRect.width > 0 && zoomBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
            MenuBarController.shared.toggleZoomPreview()
            return
        }
        if highlightBtnRect.width > 0 && highlightBtnRect.insetBy(dx: -3, dy: -3).contains(pt) {
            MenuBarController.shared.triggerHighlightWindow()
            return
        }
        if showPreview && previewStageRect.width > 0 && previewStageRect.contains(pt) {
            if event.clickCount >= 2 {
                MenuBarController.shared.toggleZoomPreview()
            } else if state == "working" || !target.isEmpty {
                MenuBarController.shared.triggerHighlightWindow()
            }
            return
        }
        if state == "stopped" {
            MenuBarController.shared.triggerResume()
        } else if state == "working" {
            MenuBarController.shared.triggerHighlightWindow()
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

        // Calm status border
        bgPath.lineWidth = highlightActive ? 2.0 : (isHovered ? 1.6 : 1.3)
        if state == "stopped" {
            NSColor(calibratedRed: 1.0, green: 0.27, blue: 0.23, alpha: 0.92).setStroke()
        } else if state == "working" {
            let borderAlpha: CGFloat = highlightActive ? 1.0 : 0.85
            NSColor(calibratedRed: 0.20, green: 0.84, blue: 0.40, alpha: borderAlpha).setStroke()
        } else {
            NSColor(calibratedWhite: 0.42, alpha: 0.62).setStroke()
        }
        bgPath.stroke()

        // Top header bar is always 44pt tall at the top of the card
        let headerMidY = bounds.maxY - 22.0
        let iconCenter = CGPoint(x: 20, y: headerMidY)

        if state == "stopped" {
            let circle = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 7.5, y: iconCenter.y - 7.5, width: 15, height: 15))
            NSColor(calibratedRed: 1.0, green: 0.23, blue: 0.19, alpha: 1.0).setFill()
            circle.fill()
            let sq = NSBezierPath(roundedRect: NSRect(x: iconCenter.x - 3.2, y: iconCenter.y - 3.2, width: 6.4, height: 6.4), xRadius: 1.1, yRadius: 1.1)
            NSColor.white.setFill()
            sq.fill()
        } else if state == "working" {
            let track = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 7.5, y: iconCenter.y - 7.5, width: 15, height: 15))
            track.lineWidth = 1.8
            NSColor(calibratedRed: 0.19, green: 0.82, blue: 0.35, alpha: 0.24).setStroke()
            track.stroke()

            let startDeg = CGFloat((spinnerPhase * 45) % 360)
            let endDeg = startDeg + 215.0
            let arc = NSBezierPath()
            arc.appendArc(withCenter: iconCenter, radius: 7.5, startAngle: startDeg, endAngle: endDeg, clockwise: false)
            arc.lineWidth = 2.0
            arc.lineCapStyle = .round
            NSColor(calibratedRed: 0.22, green: 0.90, blue: 0.42, alpha: 1.0).setStroke()
            arc.stroke()

            let dot = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 3.2, y: iconCenter.y - 3.2, width: 6.4, height: 6.4))
            NSColor(calibratedRed: 0.22, green: 0.90, blue: 0.42, alpha: 1.0).setFill()
            dot.fill()
        } else {
            let dotColor = justResumed
                ? NSColor(calibratedRed: 0.19, green: 0.82, blue: 0.35, alpha: 0.9)
                : NSColor(calibratedWhite: 0.56, alpha: 0.85)
            let circle = NSBezierPath(ovalIn: NSRect(x: iconCenter.x - 5.5, y: iconCenter.y - 5.5, width: 11, height: 11))
            dotColor.setFill()
            circle.fill()
        }

        // Right CTA Pill Buttons in Header
        closeRect = .zero
        highlightBtnRect = .zero
        togglePreviewBtnRect = .zero
        zoomBtnRect = .zero
        pinBtnRect = .zero
        stopBtnRect = .zero
        previewStageRect = .zero
        sessionTabRects = []

        var rightEdge = bounds.maxX - 9
        var leftOfButtons = rightEdge
        let btnH: CGFloat = 24

        // Close / Unpin X button
        if isPopoverMode || state == "stopped" || state == "idle" || (state == "working" && !isLiveInFlight) {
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
            rightEdge = xRect.minX - 5
            leftOfButtons = rightEdge
        }

        // Stop / Resume button
        if state == "stopped" || state == "working" {
            let btnText: String
            let btnIcon: FMUIcon
            let btnColor: NSColor
            if state == "stopped" {
                btnText = "Resume"
                btnIcon = .play
                btnColor = (isStopHovered || (isHovered && !isCloseHovered && !isPinHovered))
                    ? NSColor(calibratedRed: 0.20, green: 0.78, blue: 0.35, alpha: 1.0)
                    : NSColor(calibratedRed: 0.16, green: 0.68, blue: 0.29, alpha: 1.0)
            } else {
                btnText = "Stop"
                btnIcon = .stop
                btnColor = isStopHovered
                    ? NSColor(calibratedRed: 1.0, green: 0.28, blue: 0.24, alpha: 1.0)
                    : NSColor(calibratedRed: 0.90, green: 0.20, blue: 0.18, alpha: 1.0)
            }

            let btnAttrs: [NSAttributedString.Key: Any] = [
                .font: HudFonts.bold11,
                .foregroundColor: NSColor.white
            ]
            let btnAttrStr = NSAttributedString(string: btnText, attributes: btnAttrs)
            let btnTextSz = btnAttrStr.size()
            let btnW = ceil(btnTextSz.width) + 25
            let btnRect = NSRect(x: rightEdge - btnW, y: headerMidY - btnH / 2, width: btnW, height: btnH)
            stopBtnRect = btnRect
            let btnPath = NSBezierPath(roundedRect: btnRect, xRadius: 6, yRadius: 6)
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

        // Pin / Unpin PiP button
        do {
            let pinAttrs: [NSAttributedString.Key: Any] = [
                .font: HudFonts.semibold105,
                .foregroundColor: NSColor.white
            ]
            let pinStr = NSAttributedString(string: isPopoverMode ? "Pin" : "", attributes: pinAttrs)
            let pinW: CGFloat = isPopoverMode ? (ceil(pinStr.size().width) + 22) : 24
            let pinRect = NSRect(x: leftOfButtons - pinW, y: headerMidY - btnH / 2, width: pinW, height: btnH)
            pinBtnRect = pinRect
            let pinPath = NSBezierPath(roundedRect: pinRect, xRadius: 6, yRadius: 6)
            let pinActive = !isPopoverMode && isPinnedLiveView
            let fillWhite: CGFloat = pinActive ? 0.28 : (isPinHovered ? 0.32 : 0.20)
            NSColor(calibratedWhite: fillWhite, alpha: 0.90).setFill()
            pinPath.fill()
            pinPath.lineWidth = pinActive ? 1.2 : 1.0
            if pinActive {
                NSColor(calibratedRed: 0.30, green: 0.86, blue: 0.50, alpha: 0.85).setStroke()
            } else {
                NSColor(calibratedWhite: isPinHovered ? 0.65 : 0.38, alpha: 0.85).setStroke()
            }
            pinPath.stroke()
            if isPopoverMode {
                drawIconLabel(.pin, pinStr, centeredIn: pinRect, iconSize: 10, color: .white)
            } else {
                FMUIcon.pin.draw(in: NSRect(x: pinRect.midX - 5.5, y: pinRect.midY - 5.5, width: 11, height: 11), color: .white)
            }
            leftOfButtons = pinRect.minX - 5
        }

        // Preview toggle button (explicit 1-click "Preview: On/Off" in popover, chevron in pinned PiP) + Zoom + Highlight
        if state == "working" || state == "idle" {
            if isPopoverMode {
                let togText = showPreview ? "Preview: On" : "Preview: Off"
                let togAttrs: [NSAttributedString.Key: Any] = [
                    .font: HudFonts.semibold105,
                    .foregroundColor: showPreview
                        ? NSColor.white
                        : NSColor(calibratedWhite: 0.78, alpha: 0.95)
                ]
                let togStr = NSAttributedString(string: togText, attributes: togAttrs)
                let togW = ceil(togStr.size().width) + 14
                let togRect = NSRect(x: leftOfButtons - togW, y: headerMidY - btnH / 2, width: togW, height: btnH)
                togglePreviewBtnRect = togRect
                let togPath = NSBezierPath(roundedRect: togRect, xRadius: 6, yRadius: 6)
                let fillW: CGFloat = showPreview ? (isTogglePreviewHovered ? 0.30 : 0.22) : (isTogglePreviewHovered ? 0.24 : 0.14)
                NSColor(calibratedWhite: fillW, alpha: 0.90).setFill()
                togPath.fill()
                togPath.lineWidth = showPreview ? 1.1 : 1.0
                if showPreview {
                    NSColor(calibratedRed: 0.26, green: 0.86, blue: 0.46, alpha: 0.80).setStroke()
                } else {
                    NSColor(calibratedWhite: isTogglePreviewHovered ? 0.60 : 0.35, alpha: 0.85).setStroke()
                }
                togPath.stroke()
                let sz = togStr.size()
                togStr.draw(in: NSRect(x: togRect.midX - sz.width / 2.0, y: togRect.midY - sz.height / 2.0, width: ceil(sz.width) + 1, height: ceil(sz.height) + 1))
                leftOfButtons = togRect.minX - 5
            } else {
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
            }

            if showPreview && (state == "working" || previewImage != nil) {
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

            if state == "working" || !target.isEmpty {
                let hlText = highlightActive ? "Active" : "Highlight"
                let hlAttrs: [NSAttributedString.Key: Any] = [
                    .font: HudFonts.semibold105,
                    .foregroundColor: NSColor.white
                ]
                let hlStr = NSAttributedString(string: hlText, attributes: hlAttrs)
                let hlSz = hlStr.size()
                let hlW = ceil(hlSz.width) + 24
                let hlRect = NSRect(x: leftOfButtons - hlW, y: headerMidY - btnH / 2, width: hlW, height: btnH)
                highlightBtnRect = hlRect
                let hlPath = NSBezierPath(roundedRect: hlRect, xRadius: 6, yRadius: 6)
                let hlAlpha: CGFloat = highlightActive ? 0.48 : (isHighlightHovered ? 0.34 : 0.20)
                NSColor(calibratedRed: 0.16, green: 0.78, blue: 0.38, alpha: hlAlpha).setFill()
                hlPath.fill()
                hlPath.lineWidth = highlightActive ? 1.4 : 1.0
                NSColor(calibratedRed: 0.25, green: 0.95, blue: 0.48, alpha: highlightActive ? 0.98 : 0.70).setStroke()
                hlPath.stroke()
                drawIconLabel(.target, hlStr, centeredIn: hlRect, iconSize: 10, color: .white)
                leftOfButtons = hlRect.minX - 6
            }
        }

        // Center 2-line title & subtitle in Header
        let textLeft: CGFloat = 34
        let maxTextW = max(60, leftOfButtons - textLeft)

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
            if justResumed {
                titleStr = "fmu Agent Resumed"
                subStr = "Ready (Idle)"
            } else {
                titleStr = isPopoverMode ? "fmu Live Preview" : "fmu Pinned · Idle"
                if !showPreview {
                    subStr = "Preview off — click Preview: Off to enable"
                } else if previewImage != nil {
                    let tgt = cleanDisplayText(target)
                    subStr = tgt.isEmpty ? "Idle — last frame" : "Idle — last frame (\(tgt))"
                } else {
                    subStr = "Idle — ready"
                }
            }
        }

        let pStyle = NSMutableParagraphStyle()
        pStyle.lineBreakMode = .byTruncatingTail

        let titleAttrs: [NSAttributedString.Key: Any] = [
            .font: HudFonts.bold115,
            .foregroundColor: state == "idle" ? NSColor(calibratedWhite: 0.88, alpha: 0.95) : NSColor.white,
            .paragraphStyle: pStyle
        ]
        let subAttrs: [NSAttributedString.Key: Any] = [
            .font: HudFonts.monoDigits10,
            .foregroundColor: NSColor(calibratedWhite: state == "idle" ? 0.65 : 0.78, alpha: 0.95),
            .paragraphStyle: pStyle
        ]

        NSAttributedString(string: titleStr, attributes: titleAttrs).draw(
            in: NSRect(x: textLeft, y: headerMidY + 1, width: maxTextW, height: 15)
        )
        NSAttributedString(string: subStr, attributes: subAttrs).draw(
            in: NSRect(x: textLeft, y: headerMidY - 14, width: maxTextW, height: 14)
        )

        // Compact Session Switcher Strip when >= 2 sessions are tracked
        let hasSessionBar = sessionTabs.count >= 2 && bounds.height > 72
        let sessionBarH: CGFloat = hasSessionBar ? 26.0 : 0.0
        if hasSessionBar {
            let barY = bounds.maxY - 44.0 - 22.0
            var tabX: CGFloat = 10.0
            let maxBarX = bounds.maxX - 10.0
            for tab in sessionTabs {
                let lblAttrs: [NSAttributedString.Key: Any] = [
                    .font: tab.selected ? HudFonts.bold95 : HudFonts.medium95,
                    .foregroundColor: tab.selected ? NSColor.white : NSColor(calibratedWhite: 0.78, alpha: 0.95)
                ]
                let shortLbl = tab.label.count > 20 ? String(tab.label.prefix(19)) + "…" : tab.label
                let lblStr = NSAttributedString(string: shortLbl, attributes: lblAttrs)
                let tabW = min(132.0, ceil(lblStr.size().width) + 22.0)
                if tabX + tabW > maxBarX { break }
                let tabRect = NSRect(x: tabX, y: barY, width: tabW, height: 19.0)
                sessionTabRects.append((key: tab.key, rect: tabRect))
                let tabPath = NSBezierPath(roundedRect: tabRect, xRadius: 5, yRadius: 5)
                let isTabHov = (hoveredSessionKey == tab.key)
                if tab.selected {
                    NSColor(calibratedRed: 0.16, green: 0.42, blue: 0.25, alpha: 0.78).setFill()
                } else {
                    NSColor(calibratedWhite: isTabHov ? 0.26 : 0.16, alpha: 0.85).setFill()
                }
                tabPath.fill()
                tabPath.lineWidth = tab.selected ? 1.1 : 0.8
                if tab.selected {
                    NSColor(calibratedRed: 0.26, green: 0.90, blue: 0.46, alpha: 0.90).setStroke()
                } else {
                    NSColor(calibratedWhite: 0.36, alpha: 0.70).setStroke()
                }
                tabPath.stroke()

                let dotColor = tab.active
                    ? NSColor(calibratedRed: 0.22, green: 0.92, blue: 0.44, alpha: 1.0)
                    : NSColor(calibratedWhite: 0.56, alpha: 0.85)
                dotColor.setFill()
                NSBezierPath(ovalIn: NSRect(x: tabRect.minX + 6, y: tabRect.midY - 2.5, width: 5, height: 5)).fill()
                let sz = lblStr.size()
                lblStr.draw(in: NSRect(x: tabRect.minX + 14, y: tabRect.midY - sz.height / 2.0, width: tabW - 18, height: ceil(sz.height) + 1))
                tabX += tabW + 5.0
            }
        }

        // Real-Time Pixel Live Screen Stage below Header (working OR idle dimmed last-frame)
        if (state == "working" || state == "idle") && showPreview && bounds.height > (82 + sessionBarH) {
            let stage = NSRect(x: 8, y: 8, width: bounds.width - 16, height: bounds.height - 50 - sessionBarH)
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
                if state == "idle" {
                    ctx.setAlpha(0.55)
                }
                ctx.draw(cgImg, in: winDrawRect)
                ctx.restoreGState()

                let winFramePath = NSBezierPath(roundedRect: winDrawRect, xRadius: 5, yRadius: 5)
                winFramePath.lineWidth = 1.0
                NSColor(calibratedWhite: 0.58, alpha: state == "idle" ? 0.28 : 0.45).setStroke()
                winFramePath.stroke()

                // Subtle top-left LIVE / IDLE stream badge
                let liveColor: NSColor
                let liveStr: NSAttributedString
                let liveSz: NSSize
                if state == "idle" {
                    liveColor = HudFonts.idleLastFrameColor
                    liveStr = HudFonts.idleLastFrameStr
                    liveSz = HudFonts.idleLastFrameSize
                } else if isLiveInFlight {
                    liveColor = HudFonts.liveInFlightColor
                    liveStr = HudFonts.liveInFlightStr
                    liveSz = HudFonts.liveInFlightSize
                } else {
                    liveColor = HudFonts.liveHoldColor
                    liveStr = HudFonts.liveHoldStr
                    liveSz = HudFonts.liveHoldSize
                }
                let liveRect = NSRect(
                    x: winDrawRect.minX + 6,
                    y: winDrawRect.maxY - liveSz.height - 8,
                    width: ceil(liveSz.width) + 19,
                    height: ceil(liveSz.height) + 4
                )
                let liveBg = NSBezierPath(roundedRect: liveRect, xRadius: 4, yRadius: 4)
                NSColor(calibratedRed: 0.04, green: 0.06, blue: 0.09, alpha: 0.80).setFill()
                liveBg.fill()
                liveColor.setFill()
                NSBezierPath(ovalIn: NSRect(x: liveRect.minX + 5, y: liveRect.midY - 2.5, width: 5, height: 5)).fill()
                liveStr.draw(at: NSPoint(x: liveRect.minX + 14, y: liveRect.minY + 2))

                // Draw Virtual Cursor & pulsing target reticle ONLY when working and coordinate exists
                let coordW = max(1.0, coordRect.width)
                let coordH = max(1.0, coordRect.height)
                if state == "working", let cpt = cursorPt {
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
                                .font: HudFonts.bold95,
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
                // Honest waiting/idle state when no frame has arrived yet
                let emptyRect = viewport.insetBy(dx: 4, dy: 4)
                let emptyPath = NSBezierPath(roundedRect: emptyRect, xRadius: 6, yRadius: 6)
                NSColor(calibratedRed: 0.07, green: 0.09, blue: 0.12, alpha: 1.0).setFill()
                emptyPath.fill()
                emptyPath.lineWidth = 1.0
                NSColor(calibratedWhite: 0.30, alpha: 0.50).setStroke()
                emptyPath.stroke()

                let msg: String
                if state == "idle" {
                    msg = "Idle — frames appear here when an agent runs"
                } else if surface == "app" && !screenCaptureGranted {
                    msg = "Screen Recording denied. Check System Settings > Privacy & Security > Screen & System Audio Recording, verify the app macOS identifies and allow it only if trusted, then restart the host or run fmu --reset"
                } else {
                    let tgt = cleanDisplayText(target.isEmpty ? "screen" : target)
                    msg = "Connecting live pixel stream for \(tgt)…"
                }
                let mStyle = NSMutableParagraphStyle()
                mStyle.alignment = .center
                mStyle.lineBreakMode = .byWordWrapping
                let mAttrs: [NSAttributedString.Key: Any] = [
                    .font: HudFonts.medium11,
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

            // Bottom caption strip inside stage
            let capLeftAttrs: [NSAttributedString.Key: Any] = [
                .font: HudFonts.semibold95,
                .foregroundColor: NSColor(calibratedWhite: 0.78, alpha: 0.95)
            ]
            let capRightAttrs: [NSAttributedString.Key: Any] = [
                .font: (highlightActive || isPreviewHovered) ? HudFonts.semibold95 : HudFonts.medium95,
                .foregroundColor: (highlightActive || isPreviewHovered)
                    ? NSColor(calibratedRed: 0.32, green: 0.98, blue: 0.54, alpha: 1.0)
                    : NSColor(calibratedWhite: 0.62, alpha: 0.90)
            ]
            let leftTitle: String
            if state == "idle" {
                leftTitle = previewImage != nil ? "Idle — Last Frame" : "Idle"
            } else if surface == "web" || surface == "browser" {
                leftTitle = isHeadlessWeb ? "Headless Tab Stream" : "Live Tab Stream"
            } else {
                leftTitle = "Live App Window"
            }
            let rightTitle: String
            if highlightActive {
                rightTitle = isHeadlessWeb ? "Active in Headless Stream" : "Highlighted on Screen"
            } else if state == "idle" {
                rightTitle = isPopoverMode ? "Pin for persistent PiP" : "Pinned PiP · Drag to move"
            } else {
                rightTitle = isZoomedPreview ? "Click to highlight · Compact" : "Click to highlight · Expand HD"
            }
            let leftCap = NSAttributedString(string: leftTitle, attributes: capLeftAttrs)
            let rightCap = NSAttributedString(string: rightTitle, attributes: capRightAttrs)
            leftCap.draw(at: NSPoint(x: stage.minX + 8, y: stage.minY + 3))
            let rcSz = rightCap.size()
            rightCap.draw(at: NSPoint(x: stage.maxX - rcSz.width - 8, y: stage.minY + 3))
        }
    }
}

struct WorkSession {
    var key: String
    var agent: String
    var surface: String = "idle"
    var target: String = ""
    var op: String = ""
    var activeCount: Int = 0
    var workStartTime: Double = 0
    var lastActiveTime: Double = 0
    var lastStepCount: Int = 1
    var targetPid: pid_t = 0
    var targetWindowID: CGWindowID = 0
    var targetWinRect: CGRect = .zero
    var hasResolvedBounds: Bool = false
    var previewCoordRect: CGRect = CGRect(x: 0, y: 0, width: 1280, height: 800)
    var isHeadlessWeb: Bool = false
    var cursorPt: CGPoint? = nil
    var cursorLabel: String = ""
    var previewImage: CGImage? = nil
    var imageGeneration: UInt64 = 0
}

final class MenuBarController: NSObject {
    static let shared = MenuBarController()

    let statusLock = NSLock()
    var statusItem: NSStatusItem?
    private var tabCloseStatus: String?
    var hudPanel: FMUHudPanel?
    var hudView: FMUHudView?
    var popoverPanel: FMUHudPanel?
    var popoverView: FMUHudView?
    var highlightPanel: FMUHudPanel?
    var highlightView: FMUHighlightView?
    var pollTimer: Timer?
    private var pollTimerInterval: TimeInterval = 0
    private var popoverClickMonitor: Any?
    private var popoverKeyMonitor: Any?
    var daemonSocketPath: String = "/tmp/fmu-ax.sock"
    let previewQueue = DispatchQueue(label: "fmu.menubar.preview", qos: .utility)
    let statusUpdateQueue = DispatchQueue(label: "fmu.menubar.statusUpdate", qos: .userInteractive)
    private let sessionsQueue = DispatchQueue(label: "fmu.menubar.sessions", qos: .utility)

    private var _isStopped: Bool = false
    private var _justResumedUntil: Double = 0
    private var _highlightUntil: Double = 0
    private var _hudDismissedWhileStopped: Bool = false
    private var _liveViewEnabled: Bool = (loadFmuPrefs()["liveView"] as? Bool) ?? false
    private var _popoverVisible: Bool = false
    private var _showLivePreview: Bool = ProcessInfo.processInfo.environment["FMU_PREVIEW"] != "0" && ((loadFmuPrefs()["livePreview"] as? Bool) ?? true)
    private var _zoomedPreview: Bool = (loadFmuPrefs()["zoomedPreview"] as? Bool) ?? false
    private var _customHudOrigin: NSPoint? = {
        let prefs = loadFmuPrefs()
        if let x = (prefs["hudOriginX"] as? NSNumber)?.doubleValue,
           let y = (prefs["hudOriginY"] as? NSNumber)?.doubleValue {
            return NSPoint(x: x, y: y)
        }
        return nil
    }()
    private var _sessions: [String: WorkSession] = [:]
    private var _selectedSessionKey: String = "default"
    private var _userPinnedSelection: Bool = false
    private var _stopReason: String = ""
    private var _lastRenderedSignature: String = ""
    private var _previewGeneration: UInt64 = 0
    private var _spinnerPhase: Int = 0

    private var _previewCaptureInFlight: Bool = false
    private var _previewForcePending: Bool = false
    private var _lastCaptureTime: Double = 0
    private var _menuBarVisible: Bool = false
    private var _refreshScheduled: Bool = false
    private var _cachedScreenCapture: Bool? = nil
    private var _cachedScreenCaptureTime: Double = 0
    private var _lastWrittenWatchingFlag: Bool? = nil
    private var _cachedAgentSessions: [[String: Any]] = []
    private var _sessionsRefreshInFlight: Bool = false
    private var _lastSessionsRefreshTime: Double = 0

    func cachedScreenCaptureAccess(forceRefresh: Bool = false) -> Bool {
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        if !forceRefresh, let cached = _cachedScreenCapture, (now - _cachedScreenCaptureTime) < 1.0 {
            statusLock.unlock()
            return cached
        }
        statusLock.unlock()
        let granted = CGPreflightScreenCaptureAccess()
        statusLock.lock()
        _cachedScreenCapture = granted
        _cachedScreenCaptureTime = CFAbsoluteTimeGetCurrent()
        statusLock.unlock()
        return granted
    }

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

    var previewWatchingFlagPath: String {
        return ProcessInfo.processInfo.environment["FMU_PREVIEW_WATCHING_FILE"] ?? "/tmp/fmu-preview-watching"
    }

    var runtimeSocketPath: String {
        return ProcessInfo.processInfo.environment["FMU_RUNTIME_SOCK"] ?? "/tmp/fmu-runtime.sock"
    }

    private func normalizedSessionKey(_ agent: String?) -> String {
        let clean = (agent ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return clean.isEmpty ? "default" : clean
    }

    private func isViewerWatchingLocked() -> Bool {
        if ProcessInfo.processInfo.environment["FMU_PREVIEW"] == "0" {
            return false
        }
        return _showLivePreview && (_popoverVisible || _liveViewEnabled)
    }

    private func syncPreviewWatchingFlagLocked(force: Bool = false) {
        let watching = isViewerWatchingLocked()
        if !force && _lastWrittenWatchingFlag == watching {
            return
        }
        _lastWrittenWatchingFlag = watching
        let path = previewWatchingFlagPath
        if watching {
            try? "1\n".write(toFile: path, atomically: true, encoding: .utf8)
        } else {
            unlink(path)
        }
    }

    private func pruneSessionsLocked(now: Double) {
        if _sessions.count <= 8 { return }
        let inactive = _sessions.values
            .filter { $0.key != _selectedSessionKey && $0.activeCount == 0 && (now - $0.lastActiveTime) > 120.0 }
            .sorted { $0.lastActiveTime < $1.lastActiveTime }
        for s in inactive {
            _sessions.removeValue(forKey: s.key)
            if _sessions.count <= 8 { break }
        }
    }

    private func makeNonActivatingPanel(rect: NSRect, hasShadow: Bool, ignoresMouse: Bool = false) -> FMUHudPanel {
        let panel = FMUHudPanel(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.isFloatingPanel = true
        panel.becomesKeyOnlyIfNeeded = true
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = hasShadow
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = false
        panel.ignoresMouseEvents = ignoresMouse
        return panel
    }

    func setup(socketPath: String) {
        self.daemonSocketPath = socketPath
        if ProcessInfo.processInfo.environment["FMU_MENUBAR"] == "0" {
            return
        }
        let attachStatusItem = shouldAttachStatusItem(socketPath: socketPath)
        if attachStatusItem {
            // Fixed-width (~30pt) status item so menu bar icons never shift behind the notch
            let item = NSStatusBar.system.statusItem(withLength: 30.0)
            self.statusItem = item
            if let btn = item.button {
                btn.target = self
                btn.action = #selector(handleStatusBarClick(_:))
                btn.sendAction(on: [.leftMouseUp, .rightMouseUp])
            }
        } else {
            self.statusItem = nil
        }
        statusLock.lock()
        _menuBarVisible = attachStatusItem
        syncPreviewWatchingFlagLocked(force: true)
        statusLock.unlock()

        if ProcessInfo.processInfo.environment["FMU_HUD"] != "0" {
            // Persistent draggable pinned PiP panel (opt-in via liveView=true or Pin button)
            let panelRect = NSRect(x: 0, y: 0, width: 460, height: 320)
            let panel = makeNonActivatingPanel(rect: panelRect, hasShadow: true)
            let view = FMUHudView(frame: panelRect)
            view.isPopoverMode = false
            panel.contentView = view
            self.hudPanel = panel
            self.hudView = view

            // Anchored non-activating live preview popover (toggled by left-clicking menu bar icon)
            let popRect = NSRect(x: 0, y: 0, width: 460, height: 320)
            let popPanel = makeNonActivatingPanel(rect: popRect, hasShadow: true)
            let popView = FMUHudView(frame: popRect)
            popView.isPopoverMode = true
            popPanel.contentView = popView
            self.popoverPanel = popPanel
            self.popoverView = popView

            // Click-through highlight frame for Target Window Highlight on screen
            let hlRect = NSRect(x: 140, y: 140, width: 640, height: 480)
            let hlPanel = makeNonActivatingPanel(rect: hlRect, hasShadow: false, ignoresMouse: true)
            let hlView = FMUHighlightView(frame: hlRect)
            hlPanel.contentView = hlView
            self.highlightPanel = hlPanel
            self.highlightView = hlView
        }

        _ = checkStopped()
        refreshAgentSessionsAsync(force: true)
        applyTitleOnMain(force: true)
    }

    private func truncateLabel(_ s: String, maxChars: Int = 18) -> String {
        let clean = s.trimmingCharacters(in: .whitespacesAndNewlines)
        if clean.count <= maxChars { return clean }
        return String(clean.prefix(maxChars - 1)) + "…"
    }

    private struct DisplaySnapshot {
        let state: String
        let plainTitle: String
        let surface: String
        let target: String
        let op: String
        let agent: String
        let selectedKey: String
        let stopped: Bool
        let isLiveInFlight: Bool
        let justResumed: Bool
        let hudDismissed: Bool
        let showPreview: Bool
        let popoverVisible: Bool
        let liveViewEnabled: Bool
        let highlightActive: Bool
        let sessionTabs: [SessionTabInfo]
        let sessionCount: Int
        let selectedSession: WorkSession?
    }

    private func computeDisplayLocked(now: Double) -> DisplaySnapshot {
        let hlActive = (_highlightUntil > now)

        // Expire stale in-flight sessions
        for key in Array(_sessions.keys) {
            if var s = _sessions[key], s.activeCount > 0, s.lastActiveTime > 0, (now - s.lastActiveTime) > maxInFlightSeconds {
                s.activeCount = 0
                s.lastActiveTime = 0
                _sessions[key] = s
            }
        }

        func isSessionWorking(_ s: WorkSession) -> Bool {
            return s.activeCount > 0 || (s.lastActiveTime > 0 && (now - s.lastActiveTime) < activeHoldSeconds)
        }

        let workingSessions = _sessions.values.filter { isSessionWorking($0) }
        let anyWorking = !workingSessions.isEmpty

        // Pick selected session (auto-follow active session unless user explicitly pinned a tab that still exists)
        var selKey = _selectedSessionKey
        if _sessions[selKey] == nil {
            if let newest = workingSessions.max(by: { $0.lastActiveTime < $1.lastActiveTime }) ?? _sessions.values.max(by: { $0.lastActiveTime < $1.lastActiveTime }) {
                selKey = newest.key
                _selectedSessionKey = selKey
            }
            _userPinnedSelection = false
        } else if !_userPinnedSelection, let cur = _sessions[selKey], !isSessionWorking(cur),
                  let activeNewest = workingSessions.max(by: { $0.lastActiveTime < $1.lastActiveTime }) {
            selKey = activeNewest.key
            _selectedSessionKey = selKey
        }

        let selected = _sessions[selKey]
        let surf = selected?.surface ?? "idle"
        let tgt = selected?.target ?? ""
        let opStr = selected?.op ?? ""
        let agStr = selected?.agent ?? "default"

        // Build compact session switcher list (active or recently active within 90s)
        let visibleSessions = _sessions.values
            .filter { isSessionWorking($0) || $0.key == selKey || ($0.lastActiveTime > 0 && (now - $0.lastActiveTime) < 90.0) }
            .sorted { a, b in
                if a.key == b.key { return false }
                return a.key < b.key
            }
        let tabs: [SessionTabInfo] = visibleSessions.prefix(5).map { s in
            let who = sessionDisplayLabel(s.agent)
            let shortTgt = truncateLabel(s.target.isEmpty ? (s.surface == "web" ? "Web" : "App") : s.target, maxChars: 12)
            let lbl = who.isEmpty ? shortTgt : "\(who) · \(shortTgt)"
            return SessionTabInfo(key: s.key, label: lbl, active: isSessionWorking(s), selected: s.key == selKey)
        }

        if _isStopped {
            return DisplaySnapshot(
                state: "stopped",
                plainTitle: "fmu Stopped · Resume",
                surface: surf,
                target: tgt,
                op: opStr,
                agent: agStr,
                selectedKey: selKey,
                stopped: true,
                isLiveInFlight: false,
                justResumed: false,
                hudDismissed: _hudDismissedWhileStopped || !_liveViewEnabled,
                showPreview: false,
                popoverVisible: _popoverVisible,
                liveViewEnabled: _liveViewEnabled,
                highlightActive: hlActive,
                sessionTabs: tabs,
                sessionCount: visibleSessions.count,
                selectedSession: selected
            )
        }

        if anyWorking {
            let selWorking = selected.map { isSessionWorking($0) } ?? true
            let shortTarget = truncateLabel(tgt.isEmpty ? (surf == "web" ? "Chrome" : "macOS") : tgt, maxChars: 18)
            let shortOp = truncateLabel(opStr.isEmpty ? "work" : opStr, maxChars: 10)
            let title = "fmu Working: \(shortTarget) · \(shortOp)"
            let isLive = (selected?.activeCount ?? 0) > 0 || workingSessions.contains(where: { $0.activeCount > 0 })
            let dismissed = !_liveViewEnabled
            return DisplaySnapshot(
                state: selWorking ? "working" : "idle",
                plainTitle: title,
                surface: surf,
                target: tgt,
                op: opStr,
                agent: agStr,
                selectedKey: selKey,
                stopped: false,
                isLiveInFlight: isLive,
                justResumed: false,
                hudDismissed: dismissed,
                showPreview: _showLivePreview,
                popoverVisible: _popoverVisible,
                liveViewEnabled: _liveViewEnabled,
                highlightActive: hlActive,
                sessionTabs: tabs,
                sessionCount: visibleSessions.count,
                selectedSession: selected
            )
        }

        let justResumed = (_justResumedUntil > now)
        return DisplaySnapshot(
            state: "idle",
            plainTitle: "fmu Idle",
            surface: "idle",
            target: tgt,
            op: opStr,
            agent: agStr,
            selectedKey: selKey,
            stopped: false,
            isLiveInFlight: false,
            justResumed: justResumed,
            hudDismissed: !_liveViewEnabled,
            showPreview: _showLivePreview,
            popoverVisible: _popoverVisible,
            liveViewEnabled: _liveViewEnabled,
            highlightActive: hlActive,
            sessionTabs: tabs,
            sessionCount: visibleSessions.count,
            selectedSession: selected
        )
    }

    func dismissStoppedHud() {
        statusLock.lock()
        _hudDismissedWhileStopped = true
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func setPopoverVisible(_ visible: Bool) {
        statusLock.lock()
        if _popoverVisible == visible {
            statusLock.unlock()
            return
        }
        _popoverVisible = visible
        let shouldCapture = visible && _showLivePreview
        _previewGeneration &+= 1
        syncPreviewWatchingFlagLocked()
        statusLock.unlock()
        if shouldCapture {
            maybeCaptureWindowThumbnailAsync(force: true)
        }
        refreshUIAsync(immediateIfMain: true)
    }

    func togglePopover() {
        statusLock.lock()
        let next = !_popoverVisible
        statusLock.unlock()
        setPopoverVisible(next)
    }

    func pinFromPopover() {
        statusLock.lock()
        _popoverVisible = false
        _liveViewEnabled = true
        _showLivePreview = true
        _hudDismissedWhileStopped = false
        _previewGeneration &+= 1
        syncPreviewWatchingFlagLocked()
        statusLock.unlock()
        saveFmuPrefs(["liveView": true, "livePreview": true])
        maybeCaptureWindowThumbnailAsync(force: true)
        refreshUIAsync(immediateIfMain: true)
    }

    func selectSession(_ key: String) {
        statusLock.lock()
        guard _sessions[key] != nil else {
            statusLock.unlock()
            return
        }
        _selectedSessionKey = key
        _userPinnedSelection = true
        _previewGeneration &+= 1
        statusLock.unlock()
        maybeCaptureWindowThumbnailAsync(force: true)
        refreshUIAsync(immediateIfMain: true)
    }

    func setLiveView(_ enabled: Bool) {
        statusLock.lock()
        _liveViewEnabled = enabled
        if enabled {
            _hudDismissedWhileStopped = false
        }
        _previewGeneration &+= 1
        syncPreviewWatchingFlagLocked()
        statusLock.unlock()
        saveFmuPrefs(["liveView": enabled])
        if enabled {
            maybeCaptureWindowThumbnailAsync(force: true)
        }
        refreshUIAsync(immediateIfMain: true)
    }

    func setLivePreview(_ enabled: Bool) {
        statusLock.lock()
        _showLivePreview = enabled
        if !enabled {
            _liveViewEnabled = false
        }
        _previewGeneration &+= 1
        syncPreviewWatchingFlagLocked()
        statusLock.unlock()
        if enabled {
            saveFmuPrefs(["livePreview": true])
            maybeCaptureWindowThumbnailAsync(force: true)
        } else {
            saveFmuPrefs(["livePreview": false, "liveView": false])
        }
        refreshUIAsync(immediateIfMain: true)
    }

    func toggleLivePreview() {
        statusLock.lock()
        _showLivePreview.toggle()
        _previewGeneration &+= 1
        let shown = _showLivePreview
        syncPreviewWatchingFlagLocked()
        statusLock.unlock()
        saveFmuPrefs(["livePreview": shown])
        if shown {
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
        syncPreviewWatchingFlagLocked()
        statusLock.unlock()
        saveFmuPrefs(["livePreview": true, "zoomedPreview": zoomedNow])
        maybeCaptureWindowThumbnailAsync(force: true)
        refreshUIAsync(immediateIfMain: true)
    }

    func setCustomHudOrigin(_ origin: NSPoint?, persist: Bool = true) {
        statusLock.lock()
        _customHudOrigin = origin
        _previewGeneration &+= 1
        statusLock.unlock()
        if persist {
            if let pt = origin {
                saveFmuPrefs(["hudOriginX": Double(pt.x), "hudOriginY": Double(pt.y)])
            } else {
                saveFmuPrefs(["hudOriginX": NSNull(), "hudOriginY": NSNull()])
            }
        }
    }

    func resetHudPosition() {
        setCustomHudOrigin(nil, persist: true)
        refreshUIAsync(immediateIfMain: true)
    }

    private func resolveQuartzWindowBounds(pid: pid_t, windowID: CGWindowID, targetHint: String, surface: String) -> (wid: CGWindowID, pid: pid_t, rect: CGRect)? {
        guard let infoList = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] else {
            return nil
        }
        let lowerHint = targetHint.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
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
        // 3. Tightened fallback: for web/browser when windowID == 0, NEVER fall back to an arbitrary
        //    largest user Chrome window; require an explicit non-generic window title match.
        let genericWebHints: Set<String> = ["", "chrome", "browser", "google chrome", "chromium", "web"]
        var bestFallback: (wid: CGWindowID, pid: pid_t, rect: CGRect, score: Double)?
        for entry in infoList {
            let layer = (entry[kCGWindowLayer as String] as? Int) ?? 0
            let wid = (entry[kCGWindowNumber as String] as? UInt32) ?? 0
            guard layer == 0 && wid != 0 else { continue }
            let ownerName = (entry[kCGWindowOwnerName as String] as? String ?? "").lowercased()
            let winName = (entry[kCGWindowName as String] as? String ?? "").lowercased()
            let isMatch: Bool
            if surface == "web" || surface == "browser" {
                isMatch = !genericWebHints.contains(lowerHint)
                    && (ownerName.contains("chrome") || ownerName.contains("chromium"))
                    && winName.contains(lowerHint)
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
        let selKey = _selectedSessionKey
        let sess = _sessions[selKey]
        let curPid = sess?.targetPid ?? 0
        let curWid = sess?.targetWindowID ?? 0
        let curTarget = sess?.target ?? ""
        let curSurface = sess?.surface ?? "idle"
        let headless = sess?.isHeadlessWeb ?? false
        statusLock.unlock()

        let resolved = headless ? nil : resolveQuartzWindowBounds(pid: curPid, windowID: curWid, targetHint: curTarget, surface: curSurface)
        statusLock.lock()
        if var s = _sessions[selKey] {
            if let res = resolved {
                s.targetWindowID = res.wid
                if res.pid > 0 { s.targetPid = res.pid }
                s.targetWinRect = res.rect
                s.hasResolvedBounds = true
            } else {
                s.hasResolvedBounds = false
            }
            if s.lastActiveTime > 0 {
                s.lastActiveTime = max(s.lastActiveTime, CFAbsoluteTimeGetCurrent())
            }
            _sessions[selKey] = s
        }
        _highlightUntil = CFAbsoluteTimeGetCurrent() + max(0.5, duration)
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func updateAppCursorOnly(cursor: VirtualCursorState?, op: String? = nil, agent: String = "default") {
        let key = normalizedSessionKey(agent)
        statusLock.lock()
        var sess = _sessions[key] ?? WorkSession(key: key, agent: key)
        if let cur = cursor {
            sess.cursorPt = CGPoint(x: cur.x, y: cur.y)
            sess.cursorLabel = cur.label
        }
        if let opStr = op, !opStr.isEmpty {
            sess.op = opStr
        }
        sess.lastActiveTime = CFAbsoluteTimeGetCurrent()
        _sessions[key] = sess
        _previewGeneration &+= 1
        let watching = isViewerWatchingLocked()
        statusLock.unlock()
        if watching {
            maybeCaptureWindowThumbnailAsync(force: false)
        }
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
        forceCapture: Bool = false,
        agent: String = "default"
    ) {
        let key = normalizedSessionKey(agent)
        statusLock.lock()
        var sess = _sessions[key] ?? WorkSession(key: key, agent: key)
        let prevPid = sess.targetPid
        sess.surface = "app"
        if !appName.isEmpty { sess.target = appName }
        sess.targetPid = pid
        sess.isHeadlessWeb = false
        if windowID != 0 {
            sess.targetWindowID = windowID
        } else if prevPid != pid {
            sess.targetWindowID = 0
        }
        if winRect.width > 40 && winRect.height > 40 {
            sess.targetWinRect = winRect
            sess.hasResolvedBounds = true
            sess.previewCoordRect = winRect
        }
        // NEVER clear previewImage = nil on switch; keep last frame until new frame decodes
        if let cur = cursor {
            sess.cursorPt = CGPoint(x: cur.x, y: cur.y)
            sess.cursorLabel = cur.label
        }
        let needsInitialFrame = (sess.previewImage == nil)
        _sessions[key] = sess
        if !_userPinnedSelection {
            _selectedSessionKey = key
        }
        _previewGeneration &+= 1
        let watching = isViewerWatchingLocked()
        statusLock.unlock()
        if watching {
            maybeCaptureWindowThumbnailAsync(force: forceCapture || needsInitialFrame)
        }
        refreshUIAsync()
    }

    func pushLiveFrame(
        surface: String,
        target: String,
        op: String,
        agent: String = "default",
        cursorX: Int?,
        cursorY: Int?,
        cursorLabel: String?,
        winW: Int?,
        winH: Int?,
        previewPath: String?,
        isHeadless: Bool? = nil
    ) {
        if checkStopped() { return }
        let key = normalizedSessionKey(agent)
        statusLock.lock()
        var sess = _sessions[key] ?? WorkSession(key: key, agent: key)
        if !_isStopped && (sess.activeCount > 0 || sess.lastActiveTime > 0) {
            sess.lastActiveTime = CFAbsoluteTimeGetCurrent()
        }
        if !surface.isEmpty && sess.surface == "idle" {
            sess.surface = surface
        }
        if !target.isEmpty {
            sess.target = target
        }
        if !op.isEmpty {
            sess.op = op
        }
        if let hl = isHeadless {
            sess.isHeadlessWeb = hl
        }
        if let cx = cursorX, let cy = cursorY {
            sess.cursorPt = CGPoint(x: cx, y: cy)
        }
        if let cl = cursorLabel {
            sess.cursorLabel = cl
        }
        if let w = winW, let h = winH, w > 100, h > 80 {
            sess.previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
        }
        _sessions[key] = sess
        _previewGeneration &+= 1
        statusLock.unlock()

        updateWebWindowPreview(
            sessionKey: key,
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
        sessionKey: String = "default",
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
        let key = normalizedSessionKey(sessionKey)
        statusLock.lock()
        var sess = _sessions[key] ?? WorkSession(key: key, agent: key)
        if let hl = isHeadless {
            sess.isHeadlessWeb = hl
        }
        if let cx = cursorX, let cy = cursorY {
            sess.cursorPt = CGPoint(x: cx, y: cy)
        }
        if let cl = cursorLabel {
            sess.cursorLabel = cl
        }
        if let w = winW, let h = winH, w > 100, h > 80 {
            sess.previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
        }
        var expectedGen: UInt64 = sess.imageGeneration
        let hasValidPath = (previewPath != nil && !previewPath!.isEmpty)
        if hasValidPath {
            sess.imageGeneration &+= 1
            expectedGen = sess.imageGeneration
        }
        _sessions[key] = sess
        _previewGeneration &+= 1
        statusLock.unlock()

        if let path = previewPath, !path.isEmpty, FileManager.default.fileExists(atPath: path) {
            previewQueue.async { [weak self] in
                guard let self = self else { return }
                guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
                      !data.isEmpty,
                      let src = CGImageSourceCreateWithData(data as CFData, nil),
                      let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return }
                self.statusLock.lock()
                guard var curSess = self._sessions[key], curSess.imageGeneration == expectedGen else {
                    self.statusLock.unlock()
                    return
                }
                curSess.previewImage = img
                if curSess.previewCoordRect.width <= 100 {
                    curSess.previewCoordRect = CGRect(x: 0, y: 0, width: img.width, height: img.height)
                }
                self._sessions[key] = curSess
                self._previewGeneration &+= 1
                self.statusLock.unlock()
                self.refreshUIAsync()
            }
        }
    }

    private func maybeCaptureWindowThumbnailAsync(force: Bool = false) {
        if ProcessInfo.processInfo.environment["FMU_PREVIEW"] == "0" { return }
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        if !isViewerWatchingLocked() || _isStopped {
            statusLock.unlock()
            return
        }
        let selKey = _selectedSessionKey
        guard let sess = _sessions[selKey],
              sess.surface == "app" else {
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
        // Throttle app preview polling to <= 2 fps (0.50s) when not forced by an action update
        if !force && (now - _lastCaptureTime) < 0.50 {
            statusLock.unlock()
            return
        }
        _previewCaptureInFlight = true
        _previewForcePending = false
        _lastCaptureTime = now
        let pid = sess.targetPid
        let wid = sess.targetWindowID
        let targetHint = sess.target
        let surface = sess.surface
        let zoomed = _zoomedPreview
        let expectedGen = sess.imageGeneration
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
                    if let frame = resolvedRect,
                       let hit = WindowStreamPool.shared.latestFrame(pid: pid, windowID: resolvedWid,
                                                                    frame: frame, generation: 0) {
                        captured = hit.image
                        return
                    }
                    guard let content = await discoverWindows().value else { return }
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
                    WindowStreamPool.shared.start(win)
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
                if var curSess = self._sessions[selKey], curSess.surface == surface, curSess.imageGeneration == expectedGen {
                    if let img = captured {
                        curSess.previewImage = img
                    }
                    if let r = resolvedRect, r.width > 80 {
                        curSess.targetWinRect = r
                        curSess.hasResolvedBounds = true
                        if surface == "app" {
                            curSess.previewCoordRect = r
                        }
                    }
                    if resolvedWid != 0 {
                        curSess.targetWindowID = resolvedWid
                    }
                    self._sessions[selKey] = curSess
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
                for key in Array(_sessions.keys) {
                    _sessions[key]?.activeCount = 0
                }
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
        HeldInputGuard.shared.releaseAll()
        statusLock.lock()
        _isStopped = true
        for key in Array(_sessions.keys) {
            _sessions[key]?.activeCount = 0
        }
        _highlightUntil = 0
        _hudDismissedWhileStopped = false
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
        for key in Array(_sessions.keys) {
            _sessions[key]?.activeCount = 0
            _sessions[key]?.lastActiveTime = 0
        }
        _highlightUntil = 0
        _hudDismissedWhileStopped = false
        if wasStopped {
            _justResumedUntil = CFAbsoluteTimeGetCurrent() + 1.2
        }
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync(immediateIfMain: true)
    }

    func performPrimaryClick() {
        togglePopover()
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
        let key = normalizedSessionKey(agent)
        statusLock.lock()
        var sess = _sessions[key] ?? WorkSession(key: key, agent: key)
        if sess.activeCount == 0 {
            sess.workStartTime = now
        }
        sess.activeCount += 1
        sess.lastActiveTime = now
        _justResumedUntil = 0
        if stepCount > 0 {
            sess.lastStepCount = stepCount
        }
        let newSurf = surface.isEmpty ? "app" : surface
        // NEVER clear previewImage = nil on switch! Keep last valid frame until replaced.
        if newSurf != sess.surface && newSurf != "parallel" && sess.surface != "parallel" {
            sess.cursorPt = nil
            sess.cursorLabel = ""
            if newSurf == "web" {
                sess.targetPid = 0
                sess.targetWindowID = 0
                sess.hasResolvedBounds = false
            }
        } else if !target.isEmpty && target != sess.target {
            if newSurf == "app" || (newSurf == "web" && cursorX == nil && cursorY == nil) {
                sess.cursorPt = nil
                sess.cursorLabel = ""
            }
        }
        sess.surface = newSurf
        if let hl = isHeadless { sess.isHeadlessWeb = hl }
        if !target.isEmpty { sess.target = target }
        if !op.isEmpty { sess.op = op }
        if !agent.isEmpty { sess.agent = agent }
        if let cx = cursorX, let cy = cursorY {
            sess.cursorPt = CGPoint(x: cx, y: cy)
        }
        if let cl = cursorLabel {
            sess.cursorLabel = cl
        }
        if let w = winW, let h = winH, w > 100, h > 80 {
            sess.previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
        }
        _sessions[key] = sess
        if !_userPinnedSelection || _sessions[_selectedSessionKey] == nil {
            _selectedSessionKey = key
        }
        pruneSessionsLocked(now: now)
        _previewGeneration &+= 1
        statusLock.unlock()

        if newSurf == "web" && previewPath != nil {
            updateWebWindowPreview(
                sessionKey: key,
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

    func updateWorkOp(_ op: String, agent: String = "default") {
        if op.isEmpty || checkStopped() { return }
        let key = normalizedSessionKey(agent)
        statusLock.lock()
        var sess = _sessions[key] ?? WorkSession(key: key, agent: key)
        sess.lastActiveTime = CFAbsoluteTimeGetCurrent()
        sess.op = op
        _sessions[key] = sess
        _previewGeneration &+= 1
        statusLock.unlock()
        refreshUIAsync()
    }

    func endWork(
        surface: String,
        target: String,
        op: String,
        agent: String = "default",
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
        let key = normalizedSessionKey(agent)
        statusLock.lock()
        if forceIdle {
            for k in Array(_sessions.keys) {
                _sessions[k]?.activeCount = 0
                _sessions[k]?.lastActiveTime = 0
            }
            _userPinnedSelection = false
        } else {
            var sess = _sessions[key] ?? WorkSession(key: key, agent: key)
            sess.activeCount = max(0, sess.activeCount - 1)
            if let sc = stepCount, sc > 0 {
                sess.lastStepCount = sc
            }
            sess.lastActiveTime = CFAbsoluteTimeGetCurrent()
            if !surface.isEmpty && !(surface == "parallel" && (sess.surface == "web" || sess.surface == "app")) {
                sess.surface = surface
            }
            if let hl = isHeadless { sess.isHeadlessWeb = hl }
            if !target.isEmpty && !(surface == "parallel" && !sess.target.isEmpty) { sess.target = target }
            if !op.isEmpty { sess.op = op }
            if let cx = cursorX, let cy = cursorY {
                sess.cursorPt = CGPoint(x: cx, y: cy)
            }
            if let cl = cursorLabel {
                sess.cursorLabel = cl
            }
            if let w = winW, let h = winH, w > 100, h > 80 {
                sess.previewCoordRect = CGRect(x: 0, y: 0, width: w, height: h)
            }
            _sessions[key] = sess
        }
        _previewGeneration &+= 1
        statusLock.unlock()
        if !forceIdle && surface == "web" && (previewPath != nil || cursorX != nil) {
            updateWebWindowPreview(
                sessionKey: key,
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
        let visible = _menuBarVisible
        let hudVis = info.liveViewEnabled && !info.hudDismissed
        let popVis = info.popoverVisible
        let prevVis = info.showPreview && (hudVis || popVis)
        let hlVis = info.highlightActive
        let hasFrame = (info.selectedSession?.previewImage != nil)
        let zoomed = _zoomedPreview
        let liveViewOn = info.liveViewEnabled
        let livePreviewOn = info.showPreview
        let sessCount = info.sessionCount
        statusLock.unlock()
        let escTarget = info.target.replacingOccurrences(of: "\"", with: "'")
        let escTitle = info.plainTitle.replacingOccurrences(of: "\"", with: "'")
        return "# fmu-menubar state=\"\(info.state)\" title=\"\(escTitle)\" stopped=\(info.stopped ? "true" : "false") surface=\"\(info.surface)\" target=\"\(escTarget)\" op=\"\(info.op)\" agent=\"\(info.agent)\" visible=\(visible ? "true" : "false") hud=\(hudVis ? "true" : "false") popover=\(popVis ? "true" : "false") preview=\(prevVis ? "true" : "false") livePreview=\(livePreviewOn ? "true" : "false") hasFrame=\(hasFrame ? "true" : "false") zoomed=\(zoomed ? "true" : "false") highlight=\(hlVis ? "true" : "false") liveView=\(liveViewOn ? "true" : "false") sessions=\(sessCount) axTrusted=\(AXIsProcessTrusted() ? "true" : "false") screenCapture=\(CGPreflightScreenCaptureAccess() ? "true" : "false") pid=\(getpid())"
    }

    private func refreshUIAsync(immediateIfMain: Bool = false) {
        if immediateIfMain && Thread.isMainThread {
            applyTitleOnMain(force: false)
            return
        }
        statusLock.lock()
        if _refreshScheduled {
            statusLock.unlock()
            return
        }
        _refreshScheduled = true
        statusLock.unlock()
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.statusLock.lock()
            self._refreshScheduled = false
            self.statusLock.unlock()
            self.applyTitleOnMain(force: false)
        }
    }

    private func ensureTimerOnMain(info: DisplaySnapshot) {
        let viewerVisible = info.popoverVisible || info.liveViewEnabled
        let needsFastAnim = (viewerVisible && (info.state == "working" || info.highlightActive)) || info.highlightActive
        let needsSlowExpiry = !needsFastAnim && (info.state == "working" || info.justResumed)
        let desiredInterval: TimeInterval = needsFastAnim ? 0.20 : (needsSlowExpiry ? 1.0 : 0.0)

        if desiredInterval <= 0.0 {
            if let t = pollTimer {
                t.invalidate()
                pollTimer = nil
                pollTimerInterval = 0
            }
            return
        }
        if pollTimer != nil && abs(pollTimerInterval - desiredInterval) < 0.01 {
            return
        }
        pollTimer?.invalidate()
        pollTimerInterval = desiredInterval
        let timer = Timer(timeInterval: desiredInterval, repeats: true) { [weak self] _ in
            self?.tickTimerOnMain()
        }
        RunLoop.main.add(timer, forMode: .common)
        pollTimer = timer
    }

    private func tickTimerOnMain() {
        let now = CFAbsoluteTimeGetCurrent()
        _ = checkStopped()
        statusLock.lock()
        let info = computeDisplayLocked(now: now)
        let viewerVisible = info.showPreview && (info.popoverVisible || info.liveViewEnabled)
        if (viewerVisible && info.state == "working") || info.highlightActive {
            _spinnerPhase = (_spinnerPhase + 1) % 8
        }
        statusLock.unlock()
        // Only capture native app thumbnails when viewer is visible (throttled to <=2 fps inside)
        if viewerVisible && info.state == "working" && info.surface == "app" {
            maybeCaptureWindowThumbnailAsync(force: false)
        }
        applyTitleOnMain(force: (viewerVisible && info.state == "working") || info.highlightActive)
    }

    private func installPopoverMonitorsOnMain() {
        if popoverClickMonitor == nil {
            popoverClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
                guard let self = self else { return }
                let mousePt = NSEvent.mouseLocation
                if let popWin = self.popoverPanel, popWin.isVisible, popWin.frame.contains(mousePt) {
                    return
                }
                if let btnWin = self.statusItem?.button?.window, btnWin.frame.contains(mousePt) {
                    return
                }
                self.setPopoverVisible(false)
            }
        }
        if popoverKeyMonitor == nil {
            popoverKeyMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] ev in
                if ev.keyCode == 53 {
                    self?.setPopoverVisible(false)
                }
            }
        }
    }

    private func removePopoverMonitorsOnMain() {
        if let m = popoverClickMonitor {
            NSEvent.removeMonitor(m)
            popoverClickMonitor = nil
        }
        if let m = popoverKeyMonitor {
            NSEvent.removeMonitor(m)
            popoverKeyMonitor = nil
        }
    }

    private func renderMenuBarImage(
        state: String,
        appearance: NSAppearance?
    ) -> NSImage {
        let totalW: CGFloat = 30.0
        let totalH: CGFloat = 22.0
        let isDark = (appearance?.bestMatch(from: [.darkAqua, .aqua]) ?? .darkAqua) == .darkAqua
        let glyphColor = isDark
            ? NSColor.white.withAlphaComponent(state == "idle" ? 0.78 : 0.96)
            : NSColor.black.withAlphaComponent(state == "idle" ? 0.72 : 0.92)

        let dotColor: NSColor
        if state == "stopped" {
            dotColor = NSColor(calibratedRed: 0.96, green: 0.25, blue: 0.22, alpha: 1.0)
        } else if state == "working" {
            dotColor = NSColor(calibratedRed: 0.18, green: 0.84, blue: 0.38, alpha: 0.98)
        } else {
            dotColor = NSColor(calibratedWhite: isDark ? 0.58 : 0.48, alpha: 0.75)
        }

        let img = NSImage(size: NSSize(width: totalW, height: totalH), flipped: false) { rect in
            // Calm monochrome monitor/cursor glyph centered on the left side
            let iconRect = NSRect(x: 4.5, y: rect.midY - 6.0, width: 13.0, height: 12.0)
            FMUIcon.monitor.draw(in: iconRect, color: glyphColor)

            // Calm fixed-position status dot on the right (never shifts width)
            let dotRect = NSRect(x: 20.5, y: rect.midY - 3.0, width: 6.0, height: 6.0)
            let dotPath = NSBezierPath(ovalIn: dotRect)
            dotColor.setFill()
            dotPath.fill()

            if state == "stopped" {
                let innerSq = NSBezierPath(rect: NSRect(x: dotRect.midX - 1.2, y: dotRect.midY - 1.2, width: 2.4, height: 2.4))
                NSColor.white.setFill()
                innerSq.fill()
            }
            return true
        }
        img.isTemplate = false
        return img
    }

    private func computeCardSize(
        showPrev: Bool,
        hasSessionBar: Bool,
        zoomed: Bool,
        prevImg: CGImage?,
        coordR: CGRect,
        visibleFrame vis: NSRect
    ) -> NSSize {
        let sessionExtra: CGFloat = hasSessionBar ? 26.0 : 0.0
        if !showPrev {
            return NSSize(width: 400, height: 44 + sessionExtra)
        }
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
        let hudW = round(clampedW)
        let hudH = min(vis.height - 20, round(stageH + 76.0 + sessionExtra))
        return NSSize(width: hudW, height: hudH)
    }

    private func populateHudView(
        _ view: FMUHudView,
        info: DisplaySnapshot,
        showPrev: Bool,
        spinnerPhase: Int,
        zoomed: Bool
    ) {
        let sess = info.selectedSession
        let startTs = sess?.workStartTime ?? 0
        view.state = info.state
        view.isLiveInFlight = info.isLiveInFlight
        view.elapsedSec = (info.isLiveInFlight && startTs > 0) ? max(0.0, CFAbsoluteTimeGetCurrent() - startTs) : 0.0
        view.stepCount = sess?.lastStepCount ?? 1
        view.surface = info.surface
        view.target = info.target
        view.op = info.op
        view.spinnerPhase = spinnerPhase
        view.justResumed = info.justResumed
        view.showPreview = showPrev
        view.isZoomedPreview = zoomed
        view.isPinnedLiveView = info.liveViewEnabled
        view.highlightActive = info.highlightActive
        view.isHeadlessWeb = (info.surface == "web" && (sess?.isHeadlessWeb ?? false))
        view.screenCaptureGranted = cachedScreenCaptureAccess()
        view.previewImage = sess?.previewImage
        view.coordRect = sess?.previewCoordRect ?? CGRect(x: 0, y: 0, width: 1280, height: 800)
        view.cursorPt = sess?.cursorPt
        view.cursorLabel = sess?.cursorLabel ?? ""
        view.agentLabel = info.agent
        view.sessionTabs = info.sessionTabs
        view.needsDisplay = true
    }

    private func positionAndUpdateHudOnMain(
        info: DisplaySnapshot,
        spinnerPhase: Int
    ) {
        if ProcessInfo.processInfo.environment["FMU_HUD"] == "0" {
            hudPanel?.orderOut(nil)
            popoverPanel?.orderOut(nil)
            highlightPanel?.orderOut(nil)
            removePopoverMonitorsOnMain()
            return
        }

        statusLock.lock()
        let zoomed = _zoomedPreview
        let customOrigin = _customHudOrigin
        statusLock.unlock()

        let sess = info.selectedSession
        let prevImg = sess?.previewImage
        let winR = sess?.targetWinRect ?? .zero
        let hasResolved = sess?.hasResolvedBounds ?? false
        let coordR = sess?.previewCoordRect ?? CGRect(x: 0, y: 0, width: 1280, height: 800)
        let headlessWeb = sess?.isHeadlessWeb ?? false
        let curPt = sess?.cursorPt
        let curLbl = sess?.cursorLabel ?? ""

        // 1. Update on-screen Target Window Highlight frame ONLY when we have resolved bounds
        if let hlPanel = highlightPanel, let hlView = highlightView {
            let canHighlightScreen = info.highlightActive && !info.stopped && !(info.surface == "web" && headlessWeb) && hasResolved && winR.width > 80 && winR.height > 60
            if canHighlightScreen {
                let primaryH = NSScreen.screens.first?.frame.height ?? 900.0
                let pad: CGFloat = 6.0
                let appKitRect = NSRect(
                    x: winR.origin.x - pad,
                    y: primaryH - winR.origin.y - winR.height - pad,
                    width: winR.width + pad * 2.0,
                    height: winR.height + pad * 2.0
                )
                hlView.targetLabel = info.target
                hlView.opLabel = info.op
                hlView.cursorLabel = curLbl
                if let cpt = curPt {
                    if info.surface == "app" && cpt.x >= winR.origin.x && cpt.x <= winR.maxX && cpt.y >= winR.origin.y && cpt.y <= winR.maxY {
                        hlView.cursorLocalPt = CGPoint(x: cpt.x - winR.origin.x + pad, y: cpt.y - winR.origin.y + pad)
                    } else if coordR.width > 0 && coordR.height > 0 {
                        let nx = (cpt.x - coordR.origin.x) / coordR.width
                        let ny = (cpt.y - coordR.origin.y) / coordR.height
                        if nx >= 0 && nx <= 1 && ny >= 0 && ny <= 1 {
                            hlView.cursorLocalPt = CGPoint(x: nx * winR.width + pad, y: ny * winR.height + pad)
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
                if hlPanel.frame != appKitRect {
                    hlPanel.setFrame(appKitRect, display: true)
                }
                if !hlPanel.isVisible {
                    hlPanel.orderFrontRegardless()
                }
            } else if hlPanel.isVisible {
                hlPanel.orderOut(nil)
            }
        }

        let screen = statusItem?.button?.window?.screen ?? NSScreen.main ?? NSScreen.screens.first
        let hasSessionBar = info.sessionTabs.count >= 2

        // 2. Update Anchored Non-Activating Popover Panel (toggled on menu bar left-click)
        if let popPanel = popoverPanel, let popView = popoverView {
            if info.popoverVisible {
                let showPrev = (info.state == "working" || info.state == "idle") && info.showPreview
                populateHudView(popView, info: info, showPrev: showPrev, spinnerPhase: spinnerPhase, zoomed: zoomed)
                if let scr = screen {
                    let vis = scr.visibleFrame
                    let sz = computeCardSize(showPrev: showPrev, hasSessionBar: hasSessionBar, zoomed: zoomed, prevImg: prevImg, coordR: coordR, visibleFrame: vis)
                    var anchorX = vis.maxX - sz.width - 10
                    if let btnWin = statusItem?.button?.window {
                        let btnFrame = btnWin.frame
                        anchorX = min(vis.maxX - sz.width - 8, max(vis.minX + 8, btnFrame.midX - sz.width / 2.0))
                    }
                    let targetFrame = NSRect(x: round(anchorX), y: round(vis.maxY - sz.height - 6), width: sz.width, height: sz.height)
                    if popPanel.frame != targetFrame {
                        popPanel.setFrame(targetFrame, display: true)
                    }
                }
                if !popPanel.isVisible {
                    popPanel.orderFrontRegardless()
                }
                installPopoverMonitorsOnMain()
            } else {
                if popPanel.isVisible {
                    popPanel.orderOut(nil)
                }
                removePopoverMonitorsOnMain()
            }
        }

        // 3. Update Persistent Draggable Pinned PiP Panel (only when liveView=true)
        if let panel = hudPanel, let view = hudView {
            let shouldShowHud = info.liveViewEnabled && !info.hudDismissed
            if !shouldShowHud {
                if panel.isVisible {
                    panel.orderOut(nil)
                }
            } else {
                let showPrev = (info.state == "working" || info.state == "idle") && info.showPreview
                populateHudView(view, info: info, showPrev: showPrev, spinnerPhase: spinnerPhase, zoomed: zoomed)
                if let scr = screen {
                    let vis = scr.visibleFrame
                    let sz = computeCardSize(showPrev: showPrev, hasSessionBar: hasSessionBar, zoomed: zoomed, prevImg: prevImg, coordR: coordR, visibleFrame: vis)
                    let x: CGFloat
                    let y: CGFloat
                    if let custom = customOrigin {
                        x = min(vis.maxX - sz.width - 6, max(vis.minX + 6, custom.x))
                        y = min(vis.maxY - sz.height - 6, max(vis.minY + 6, custom.y))
                    } else {
                        var anchorX = vis.maxX - sz.width - 14
                        if let btnWin = statusItem?.button?.window {
                            let btnFrame = btnWin.frame
                            anchorX = min(vis.maxX - sz.width - 10, max(vis.minX + 10, btnFrame.maxX - sz.width))
                        }
                        x = anchorX
                        y = vis.maxY - sz.height - 6
                    }
                    let targetFrame = NSRect(x: round(x), y: round(y), width: sz.width, height: sz.height)
                    if panel.frame != targetFrame {
                        panel.setFrame(targetFrame, display: true)
                    }
                }
                if !panel.isVisible {
                    panel.orderFrontRegardless()
                }
            }
        }
    }

    private func applyTitleOnMain(force: Bool) {
        guard statusItem != nil || hudPanel != nil || popoverPanel != nil || highlightPanel != nil else { return }
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        let info = computeDisplayLocked(now: now)
        let phase = _spinnerPhase
        let gen = _previewGeneration
        let zoomed = _zoomedPreview
        let viewerVisible = info.popoverVisible || info.liveViewEnabled
        let sig = "\(info.state)|\(info.plainTitle)|\(info.isLiveInFlight)|\(info.justResumed)|\(info.hudDismissed)|\(info.showPreview)|\(info.popoverVisible)|\(info.liveViewEnabled)|\(info.highlightActive)|\(zoomed)|\(info.selectedKey)|\(info.sessionCount)|\(gen)|\((viewerVisible && info.state == "working") || info.highlightActive ? phase : 0)"
        if !force && sig == _lastRenderedSignature {
            statusLock.unlock()
            ensureTimerOnMain(info: info)
            return
        }
        _lastRenderedSignature = sig
        statusLock.unlock()

        if let btn = statusItem?.button {
            let shortTarget = info.target.isEmpty ? (info.surface == "web" ? "Chrome" : "macOS") : info.target
            let img = renderMenuBarImage(
                state: info.state,
                appearance: btn.effectiveAppearance
            )
            btn.title = ""
            btn.attributedTitle = NSAttributedString(string: "")
            btn.image = img
            btn.imagePosition = .imageOnly
            btn.setAccessibilityTitle(info.plainTitle)

            if info.state == "stopped" {
                btn.toolTip = "Faster Mac Use (fmu) is STOPPED — Click for preview & Resume (Right-click for menu)"
            } else if info.state == "working" {
                btn.toolTip = "Faster Mac Use (fmu) is WORKING on \(shortTarget) (\(info.op)) — Click for live preview (Right-click for menu)"
            } else {
                btn.toolTip = "Faster Mac Use (fmu) is IDLE — Click for live preview (Right-click for menu)"
            }
        }

        positionAndUpdateHudOnMain(info: info, spinnerPhase: phase)
        ensureTimerOnMain(info: info)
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
        togglePopover()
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
        let cachedSessions = _cachedAgentSessions
        statusLock.unlock()

        // Refresh agent sessions asynchronously so opening the menu NEVER blocks the main thread
        refreshAgentSessionsAsync(force: false)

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
        let previewItem = NSMenuItem(title: "Live Preview", action: #selector(menuTogglePreviewClicked), keyEquivalent: "")
        previewItem.image = FMUIcon.monitor.menuImage()
        previewItem.state = info.showPreview ? .on : .off
        previewItem.target = self
        menu.addItem(previewItem)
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
        if !cachedSessions.isEmpty {
            let sessHeader = NSMenuItem(title: "Agent Sessions", action: nil, keyEquivalent: "")
            sessHeader.isEnabled = false
            menu.addItem(sessHeader)
            for ses in cachedSessions {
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
        if let status = tabCloseStatus {
            let item = NSMenuItem(title: status, action: nil, keyEquivalent: "")
            item.isEnabled = false
            menu.addItem(item)
        }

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
        NSApplication.shared.sendAction(action, to: item.target, from: item)
        return "# fmu-menu performed \"\(item.title)\""
    }

    private func showContextMenu() {
        setPopoverVisible(false)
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

    @objc private func menuTogglePreviewClicked() {
        toggleLivePreview()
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

    private func refreshAgentSessionsAsync(force: Bool = false) {
        let now = CFAbsoluteTimeGetCurrent()
        statusLock.lock()
        if _sessionsRefreshInFlight || (!force && (now - _lastSessionsRefreshTime) < 2.0) {
            statusLock.unlock()
            return
        }
        _sessionsRefreshInFlight = true
        statusLock.unlock()
        sessionsQueue.async { [weak self] in
            guard let self = self else { return }
            let list = self.fetchAgentSessions()
            self.statusLock.lock()
            self._cachedAgentSessions = list
            self._lastSessionsRefreshTime = CFAbsoluteTimeGetCurrent()
            self._sessionsRefreshInFlight = false
            self.statusLock.unlock()
        }
    }

    @objc private func menuCloseSessionTabsClicked(_ sender: NSMenuItem) {
        guard let owner = sender.representedObject as? String else { return }
        let rtSock = self.runtimeSocketPath
        let payload = String(data: try! JSONSerialization.data(withJSONObject: ["closeAgentTabs": true, "owner": owner, "force": true]), encoding: .utf8)!
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: payload)
            self.refreshAgentSessionsAsync(force: true)
        }
    }

    @objc private func menuSweepSafeTabsClicked() {
        let rtSock = self.runtimeSocketPath
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"cleanupTabs\":{\"forceSafeReap\":true}}")
            self.refreshAgentSessionsAsync(force: true)
        }
    }

    @objc private func menuReopenClosedTabClicked() {
        let rtSock = self.runtimeSocketPath
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"reopenClosedTab\":true}")
            self.refreshAgentSessionsAsync(force: true)
        }
    }

    @objc private func menuCloseAgentTabsClicked() {
        let rtSock = self.runtimeSocketPath
        tabCloseStatus = "Closing agent tabs…"
        DispatchQueue.global(qos: .userInteractive).async {
            let payload = #"{"closeAgentTabs":true,"all":true,"force":true,"format":"json"}"#
            let raw = trySendToDaemon(socketPath: rtSock, payload: payload, timeoutSec: 15)
            let status: String
            if let data = raw?.data(using: .utf8),
               let result = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let closed = result["closedCount"] as? Int {
                let reasons = result["skippedCounts"] as? [String: Int] ?? [:]
                let details = reasons.sorted { $0.key < $1.key }.map { "\($0.value) \($0.key)" }
                status = "Closed \(closed) Chrome tabs" + (details.isEmpty ? "" : " · Skipped " + details.joined(separator: ", "))
            } else if let error = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !error.isEmpty {
                status = "Close failed · " + String(error.prefix(100))
            } else {
                status = "Close unconfirmed · Daemon unavailable or timed out"
            }
            DispatchQueue.main.async {
                self.tabCloseStatus = status
                self.statusItem?.button?.toolTip = status
            }
            self.refreshAgentSessionsAsync(force: true)
        }
    }

    @objc private func menuQuitClicked() {
        let rtSock = self.runtimeSocketPath
        let axSock = self.daemonSocketPath
        let stopFile = self.stopFilePath
        let watchFile = self.previewWatchingFlagPath
        self.hudPanel?.orderOut(nil)
        self.popoverPanel?.orderOut(nil)
        self.highlightPanel?.orderOut(nil)
        self.removePopoverMonitorsOnMain()
        if let item = self.statusItem {
            NSStatusBar.system.removeStatusItem(item)
            self.statusItem = nil
        }
        statusLock.lock()
        _menuBarVisible = false
        _popoverVisible = false
        statusLock.unlock()
        unlink(watchFile)
        DispatchQueue.global(qos: .userInteractive).async {
            _ = trySendToDaemon(socketPath: rtSock, payload: "{\"shutdown_daemon\":true,\"force\":true}")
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
                let sel = _sessions[_selectedSessionKey]
                let needsAppFrame = (isViewerWatchingLocked() && sel?.surface == "app" && sel?.previewImage == nil)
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
        func saveSnapshots() -> [String] {
            var saved: [String] = []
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
            if let pv = self.popoverView, self.popoverPanel?.isVisible == true {
                saveViewPng(pv, name: "popover-\(pv.state).png")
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
            return saved
        }
        let saved = Thread.isMainThread ? saveSnapshots() : DispatchQueue.main.sync(execute: saveSnapshots)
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
    prevCrc: String, shouldSettle: Bool, walk: () -> AXSnapshot
) -> (snapshot: AXSnapshot, crc: String)? {
    var snapshot = walk()
    var checksum = crc32(snapshot.nodes.map { $0.compactLine }.joined(separator: "\n"))
    // Callers can still request a settling read when an app updates asynchronously.
    if shouldSettle && checksum == prevCrc {
        guard interruptibleSleep(ms: 15) else { return nil }
        snapshot = walk()
        checksum = crc32(snapshot.nodes.map { $0.compactLine }.joined(separator: "\n"))
    }
    return (snapshot, checksum)
}

// AXSheets is available on some hosts. AppKit also exposes attached sheets
// via AXChildren and standalone alerts as application windows.
struct ModalWatch {
    let root: AXUIElement
    let application: AXUIElement
    var known = Set<UInt>()

    init(root: AXUIElement, pid: pid_t) {
        self.root = root
        application = AXUIElementCreateApplication(pid)
        let (children, sheets) = modalChildren(root)
        known = Set((children + sheets + windows()).map { CFHash($0) })
    }

    private func windows() -> [AXUIElement] {
        var ref: CFTypeRef?
        AXUIElementCopyAttributeValue(application, kAXWindowsAttribute as CFString, &ref)
        return ref as? [AXUIElement] ?? []
    }

    private func newDialog(_ elements: [AXUIElement]) -> AXUIElement? {
        for element in elements where !known.contains(CFHash(element)) {
            let role = axString(element, kAXRoleAttribute)
            if role == "AXSheet" || role == "AXDialog" { return element }
            if ["AXDialog", "AXSystemDialog"].contains(axString(element, kAXSubroleAttribute)) {
                let controls = axChildren(element)
                if controls.count == 1 && axString(controls[0], kAXTitleAttribute) == "WindowSharingSessionButton" { continue }
                return element
            }
        }
        return nil
    }

    mutating func blockingModal() -> AXUIElement? {
        let (children, attached) = modalChildren(root)
        if let sheet = attached.first(where: { !known.contains(CFHash($0)) }) { return sheet }
        if let modal = newDialog(children) { return modal }
        let standalone = windows()
        if let modal = newDialog(standalone) { return modal }
        known = Set((children + attached + standalone).map { CFHash($0) })
        return nil
    }
}

private func visibleAnnotationLabel(attrs: FastAXAttrs) -> String {
    let title = cleanDisplayText(attrs.title)
    if !title.isEmpty { return title }
    if attrs.role == "statictext" || attrs.role == "popupbutton" {
        return cleanDisplayText(attrs.value)
    }
    return ""
}

private func normalizeAnnotationLabel(_ raw: String) -> String {
    cleanDisplayText(raw)
        .split(whereSeparator: { $0.isWhitespace })
        .joined(separator: " ")
        .lowercased()
}

private func resolveAnnotationCaption(kind: AnnotationSpec.Kind, step: Int?, rawText: String?, visibleLabel: String) -> String? {
    let caption = cleanDisplayText(String((rawText ?? "").prefix(120)))
    guard !caption.isEmpty else { return nil }
    if kind == .card || (kind == .label && step == nil) { return caption }
    let vis = normalizeAnnotationLabel(visibleLabel)
    if !vis.isEmpty && normalizeAnnotationLabel(caption) == vis { return nil }
    return caption
}

private func renderAnnotations(_ req: BatchRequest, app: TargetApp, snapshots: WindowSnapshots,
                               title: String, live: () -> LiveWindow, walk: () -> AXSnapshot) -> String {
    let window = live()
    let frame = window.token.frame
    let preview = req.dryRun == true
    let steps = req.previewSteps ?? req.steps ?? []
    guard !preview || steps.count <= 99 else { return "Error: preview supports up to 99 steps" }
    guard window.token.rejection(at: window, expectedTitle: title) == nil,
          quartzWindowInfo(pid: app.pid, windowID: window.token.windowId).onscreen else {
        return "Error: annotation window unavailable"
    }
    var tree: AXSnapshot?
    func resolve(_ t: StepSpec) -> (CGRect, String, String)? {
        if let uid = t.effectiveUid, uid.hasPrefix("@o") {
            guard case .matched(let n) = resolveOCRTarget(snapshot: { snapshots.ocr }, uid: uid, name: nil,
                expectedTitle: title, isStopped: { MenuBarController.shared.checkStopped() },
                readLive: { window }) else { return nil }
            return (ocrBox(n), "\(uid) text \(n.label)", n.label)
        }
        let source: AXSnapshot
        let index: Int
        if let ref = t.explicitUidTarget {
            guard let uid = parseNormalizedAxUid(ref), let snapshot = snapshots.tree(containing: uid),
                  snapshot.token == window.token, let i = snapshot.indices[uid] else { return nil }
            source = snapshot
            index = i
        } else if let rx = t.rx, let ry = t.ry, (0...1).contains(rx), (0...1).contains(ry) {
            let pt = resolveRelativePoint(frame: frame, rx: rx, ry: ry)
            return (CGRect(x: pt.x - 10, y: pt.y - 10, width: 20, height: 20), "point", "")
        } else if let x = t.x, let y = t.y {
            guard (t.w ?? 20) > 0, (t.h ?? 20) > 0 else { return nil }
            let rect = CGRect(x: CGFloat(x) - (t.w == nil ? 10 : 0), y: CGFloat(y) - (t.h == nil ? 10 : 0),
                              width: CGFloat(t.w ?? 20), height: CGFloat(t.h ?? 20))
            return (rect, "point", "")
        } else {
            guard t.index != nil || t.effectiveName != nil else { return nil }
            if tree == nil { tree = walk() }
            source = tree!
            if let i = t.index, i > 0, i <= source.nodes.count {
                index = i - 1
            } else if let name = t.effectiveName, !name.hasPrefix("@"),
                      let i = t.matchIndex(in: source.nodes, frame: frame, title: title) {
                index = i
            } else { return nil }
        }
        let element = source.elements[index]
        var id = kCGNullWindowID
        guard _AXUIElementGetWindow(element, &id) == .success, id == window.token.windowId else { return nil }
        let a = readBatchedAttrs(element)
        let node = source.nodes[index]
        guard !a.role.isEmpty, a.w > 0, a.h > 0, !preview || a.enabled else { return nil }
        return (CGRect(x: a.x, y: a.y, width: a.w, height: a.h), "\(node.uid) \(node.role) \(node.label)", visibleAnnotationLabel(attrs: a))
    }
    let items = preview ? steps.enumerated().map { i, s in
        AnnotationSpec(target: s, kind: .step, step: i + 1,
                       text: s.caption ?? (s.effectiveOp.isEmpty ? s.text : s.effectiveOp), ttlMs: req.ttlMs)
    } : req.annotate ?? []
    var marks: [AnnotationMark] = []
    var lines: [String] = []
    let ids = items.compactMap(\.id)
    guard Set(ids).count == ids.count else { return "Error: duplicate annotation ID" }
    let now = visualClock()
    for (i, var item) in items.enumerated() {
        if item.kind == .step && item.step == nil { item.step = i + 1 }
        let ttl = item.ttlMs ?? 8000
        guard item.rgb != nil, (1...99).contains(item.step ?? 1), ttl >= 0 else { return "Error: invalid annotation" }
        let id = item.id ?? "@" + UUID().uuidString.prefix(8)
        guard let (box, description, visibleLabel) = resolve(item.target), !box.isEmpty,
              frame.contains(CGPoint(x: box.midX, y: box.midY)) else {
            lines.append("\(i+1) \(id) error=target missing, stale or hidden")
            continue
        }
        item.text = resolveAnnotationCaption(kind: item.kind ?? .box, step: item.step, rawText: item.text, visibleLabel: visibleLabel)
        marks.append(AnnotationMark(id: id, owner: req.effectiveAgent, app: req.app!.lowercased(), pid: app.pid,
                     windowID: window.token.windowId, spec: item, preview: preview,
                     includeInCapture: item.includeInCapture ?? req.includeInCapture ?? false,
                     expires: ttl == 0 ? .infinity : now + Double(ttl)/1000, frame: frame, box: box))
        let coords = [box.minX, box.minY, box.width, box.height].map { String(format: "%.0f", Double($0)) }.joined(separator: ",")
        lines.append("\(i+1) \(id) box=[\(coords)] \(description)")
    }
    if let reason = window.token.rejection(at: live(), expectedTitle: title) {
        return "Error: stale annotation window (\(reason))"
    }
    if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
    onAnnotationMain {
        FMUAnnotationController.shared.show(marks, owner: req.effectiveAgent, window: window.token.windowId, preview: preview)
    }
    let header = "# \(preview ? "dry_run" : "annotations") resolved=\(marks.count)/\(items.count)"
    return ([header] + lines).joined(separator: "\n")
}

func handleControlRequest(_ req: BatchRequest) -> String? {
    if let upd = req.statusUpdate {
        return MenuBarController.shared.statusUpdateQueue.sync {
            let st = (upd.state ?? "").lowercased()
            let ag = upd.agent ?? req.effectiveAgent
            if st == "working" {
                MenuBarController.shared.beginWork(
                    surface: upd.surface ?? "web",
                    target: upd.target ?? "Chrome",
                    op: upd.op ?? "work",
                    stepCount: upd.stepCount ?? 1,
                    agent: ag,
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
                    agent: ag,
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
                    agent: ag,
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
    }

    if let snapDir = req.dumpUiSnapshots, !snapDir.isEmpty {
        return MenuBarController.shared.dumpUiSnapshots(toDir: snapDir)
    }

    if req.highlightWindow == true {
        MenuBarController.shared.triggerHighlightWindow()
        return MenuBarController.shared.statusLine()
    }

    if req.menuOutline == true {
        let outline = MenuBarController.shared.menuOutline
        return Thread.isMainThread ? outline() : DispatchQueue.main.sync(execute: outline)
    }

    if let path = req.menuAction {
        let action = { MenuBarController.shared.performMenuAction(path: path) }
        return Thread.isMainThread ? action() : DispatchQueue.main.sync(execute: action)
    }

    if let enabled = req.liveView {
        MenuBarController.shared.setLiveView(enabled)
        return MenuBarController.shared.statusLine()
    }

    if let popVisible = req.popover {
        MenuBarController.shared.setPopoverVisible(popVisible)
        return MenuBarController.shared.statusLine()
    }

    if let selKey = req.selectSession, !selKey.isEmpty {
        MenuBarController.shared.selectSession(selKey)
        return MenuBarController.shared.statusLine()
    }

    if let enabled = req.livePreview {
        MenuBarController.shared.setLivePreview(enabled)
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
        return MenuBarController.shared.statusLine() + HeldInputGuard.shared.receipt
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
        _ = MenuBarController.shared.cachedScreenCaptureAccess(forceRefresh: true)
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
    let visual = req.dryRun == true || req.annotate != nil
    if !visual, let clear = req.clearAnnotations {
        let ids: [String]?
        switch clear {
        case .all: ids = nil
        case .ids(let selected): ids = selected
        }
        let count = onAnnotationMain {
            FMUAnnotationController.shared.clear(owner: req.effectiveAgent, app: req.app, ids: ids)
        }
        return "# annotations cleared=\(count)"
    }
    if visual && MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
    if !visual, let ctrl = handleControlRequest(req) {
        return ctrl
    }

    let state = EngineState.shared
    state.lock.lock()
    defer { state.lock.unlock() }
    HeldInputGuard.shared.beginRequest()

    if req.getCursors == true {
        let sorted = state.agentCursors.values.sorted { $0.agent < $1.agent }
        var lines = ["# ax-cursors count=\(sorted.count)"]
        for c in sorted {
            lines.append("@cursor agent=\"\(c.agent)\" surface=app app=\"\(c.app)\" uid=\(c.uid) pos=(\(c.x),\(c.y)) op=\(c.lastOp)")
        }
        return lines.joined(separator: "\n")
    }

    if !visual && req.reset == true {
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
    // On a cold request, enumerate shareable windows in parallel with AX
    // discovery. Only the resolved PID and window ID can select pixels.
    let firstOp = req.steps?.first?.effectiveOp ?? (req.diff == true ? "diff" : "snap")
    let startsWithWait = firstOp == "waitForVisualChange" || firstOp == "waitForVisualQuiet"
    var discovery: Task<SCShareableContent?, Never>?
    if #available(macOS 14.0, *), !visual, state.appCache[appName.lowercased()] == nil,
       startsWithWait || firstOp == "ocr" || (req.steps?.isEmpty != false && req.ocr == true),
       CGPreflightScreenCaptureAccess() {
        discovery = discoverWindows()
    }
    guard var app = findApp(nameOrBundle: appName, launchIfNeeded: !visual) else {
        return "Error: app not found (\(appName))"
    }

    let agentId = req.effectiveAgent
    var lastExecutedOp = firstOp
    let totalSteps = req.steps?.count ?? 0
    let hasQuery = req.rootUid != nil || !(req.query ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    let root: AXUIElement
    let windowTitle: String
    switch resolveTargetWindow(
        app,
        windowFilter: req.effectiveWindowFilter,
        windowIndex: req.effectiveWindowIndex,
        urlFilter: req.effectiveUrlFilter,
        allowCrossSpace: req.allowCrossSpace == true, wakeAX: !visual
    ) {
    case .notFound(let errMsg):
        return errMsg
    case .matched(let r, let wt):
        root = r
        windowTitle = wt
    }
    let winTitle = windowTitle.isEmpty ? app.name : windowTitle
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
        winTitle: windowTitle,
        skipWebArea: skipWebArea
    )
    let baselineKey = "\(agentId)|\(winKey)"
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
        && req.diff != false && req.full != true
        && stepsList.contains(where: { $0.effectiveOp == "screenshot" })
        && stepsList.allSatisfy({ let op = $0.effectiveOp; return op == "screenshot" || op == "wait" || op == "sleep" || op == "settle" })
    // A visual wait needs its baseline before the first AX walk or lazy
    // accessibility retry. The post-wait walk supplies the returned snapshot.
    let visualWaitOnly = !hasQuery && !continuityMode && stepsList.count == 1 && startsWithWait
    var snapshots = state.snapshots[winKey] ?? WindowSnapshots()
    defer {
        if canPersistWindowState { state.snapshots[winKey] = snapshots }
    }
    // Serialized input and asynchronous AX notifications both invalidate refs.
    var generation: UInt64 { snapshots.generation &+ state.currentPidSeq(app.pid) }

    func windowFrame(_ attrs: FastAXAttrs, _ wid: CGWindowID) -> CGRect {
        if attrs.w > 40 && attrs.h > 40 {
            return CGRect(x: attrs.x, y: attrs.y, width: attrs.w, height: attrs.h)
        }
        guard wid != kCGNullWindowID else { return .zero }
        return quartzWindowInfo(pid: app.pid, windowID: wid).bounds ?? .zero
    }
    func liveWindowFrame() -> CGRect {
        windowFrame(readBatchedAttrs(root), app.windowID)
    }
    func liveWindowIdentity() -> LiveWindow {
        let alive = isProcessAndAXAlive(app.pid)
        var wid = kCGNullWindowID
        if _AXUIElementGetWindow(root, &wid) != .success { wid = kCGNullWindowID }
        let attrs = readBatchedAttrs(root)
        let frame = windowFrame(attrs, wid)
        let id = resolvedWindowID(
            pid: app.pid, live: (wid, attrs.title, frame, alive), continuityMode: continuityMode,
            hasExplicitWindowSelector: hasExplicitWindowSelector,
            windowInfo: { CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] ?? [] }
        )
        return (SnapshotToken(windowId: id, frame: frame, generation: generation), attrs.title, alive)
    }
    let walkRoot: AXUIElement
    if let uid = req.rootUid {
        guard let source = snapshots.tree(containing: uid), let index = source.indices[uid],
              source.token.rejection(at: liveWindowIdentity(), expectedTitle: windowTitle) == nil else {
            return "Error: stale or unknown rootUid \(uid) in this window"
        }
        walkRoot = source.elements[index]
    } else {
        walkRoot = root
    }
    if visual {
        return renderAnnotations(req, app: app, snapshots: snapshots, title: windowTitle, live: liveWindowIdentity) {
            walkAXTree(walkRoot, winKey: winKey, token: liveWindowIdentity().token,
                       rootUid: req.rootUid, skipWebArea: skipWebArea)
        }
    }
    let workAgent = req.agentLabel ?? agentId
    MenuBarController.shared.beginWork(
        surface: "app",
        target: app.name,
        op: firstOp,
        stepCount: max(1, totalSteps),
        agent: workAgent
    )
    defer {
        MenuBarController.shared.endWork(surface: "app", target: app.name, op: lastExecutedOp, agent: workAgent, stepCount: max(1, totalSteps))
    }
    func walk() -> AXSnapshot {
        if canPersistWindowState && !hasQuery { _ = state.consumeDirtyState(app.pid) }
        let token = continuityMode && !hasKnownWindowID ? liveWindowIdentity().token
            : SnapshotToken(windowId: app.windowID, frame: liveWindowFrame(), generation: generation)
        return walkAXTree(walkRoot, winKey: winKey, token: token, rootUid: req.rootUid,
                          query: req.query, skipWebArea: skipWebArea)
    }

    let fullRead = !hasSteps && (req.full == true || req.diff == false)
    var ax: AXSnapshot
    if isPureScreenshotOnly || visualWaitOnly {
        ax = AXSnapshot(token: SnapshotToken(windowId: app.windowID, frame: .zero, generation: generation),
                        nodes: [], elements: [], prunedWebArea: false)
    } else if !hasQuery && !fullRead, let cached = snapshots.ax, !cached.nodes.isEmpty {
        if hasSteps || cached.token.generation == generation {
            ax = cached
        } else {
            let dirty = state.consumeDirtyState(app.pid)
            let token = SnapshotToken(windowId: app.windowID, frame: liveWindowFrame(), generation: snapshots.generation &+ dirty.seq)
            if hasKnownWindowID, !dirty.structural, !dirty.hashes.isEmpty, cached.token.boundsHash == token.boundsHash,
               let refreshed = refreshDirtyLeavesInPlace(nodes: cached.nodes, elements: cached.elements,
                                                        dirtyHashes: dirty.hashes, refreshValueBearers: true) {
                ax = AXSnapshot(token: token, nodes: refreshed, elements: cached.elements, prunedWebArea: cached.prunedWebArea,
                                visited: cached.visited, truncated: cached.truncated)
            } else {
                ax = walk()
            }
        }
    } else {
        ax = walk()
    }

    func filterOverlays(_ texts: [String]) {
        let (nodes, elements) = filterStaleContinuityOverlayNodes(nodes: ax.nodes, elements: ax.elements, ocrTexts: texts)
        if nodes.count != ax.nodes.count {
            ax = AXSnapshot(token: ax.token, nodes: nodes, elements: elements, prunedWebArea: ax.prunedWebArea,
                            visited: ax.visited, truncated: ax.truncated)
        }
    }
    if req.rootUid == nil && !isPureScreenshotOnly && !visualWaitOnly && state.pendingLazyWalk.remove(app.pid) != nil {
        let coverage = classifyAXSurface(nodes: ax.nodes, winFrame: ax.token.frame, winTitle: winTitle,
                                         axTrusted: true, prunedBrowserWebArea: skipWebArea && ax.prunedWebArea,
                                         continuityMode: continuityMode)
        if ax.nodes.isEmpty {
            guard interruptibleSleep(ms: 120) else { return userStoppedErrorMessage }
            ax = walk()
        } else if case .axBlind = coverage, hasSteps || req.ocr != true {
            guard interruptibleSleep(ms: 40) else { return userStoppedErrorMessage }
            ax = walk()
        }
    }

    if canPersistWindowState && !hadBaseline && hasSteps && !hasQuery && !ax.nodes.isEmpty {
        state.windowBaselines[baselineKey] = ax.nodes
        state.windowCrc[baselineKey] = crc32(ax.nodes.map { $0.compactLine }.joined(separator: "\n"))
    }
    let prevNodes = canPersistWindowState ? (state.windowBaselines[baselineKey] ?? []) : []
    let prevCrc = canPersistWindowState ? (state.windowCrc[baselineKey] ?? "") : ""

    var foregroundHID = false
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
    var captureMetrics = ""
    var cropRatio: Double?
    var visualWaitMs: Double?
    func captureWindow(exact: Bool, fresh: Bool = false, resolvedFrame: CGRect? = nil) -> WindowCapture? {
        if let cachedCapture, (!fresh || cachedCapture.history == nil),
           cachedCapture.token.rejection(at: liveWindowIdentity(), expectedTitle: windowTitle) == nil {
            return cachedCapture
        }
        var target = app
        if continuityMode && !hasKnownWindowID && !hasExplicitWindowSelector {
            target.windowID = liveWindowIdentity().token.windowId
        }
        let allowed = discovery != nil || CGPreflightScreenCaptureAccess()
        probedScreenRecording = allowed
        let started = visualClock()
        cachedCapture = captureAppWindowCGImage(app: target, generation: generation, requireExactWindow: exact,
                                               useStream: !fresh, resolvedFrame: resolvedFrame, permitted: allowed,
                                               discovery: discovery)
        discovery = nil
        if let cachedCapture {
            let source = cachedCapture.history == nil ? "scscreenshot" : "scstream_ring"
            captureMetrics = " capture_source=\(source) capture_ms=\(String(format: "%.3f", (visualClock() - started) * 1000))"
        }
        return cachedCapture
    }

    func readOCR(clip: WindowClip? = nil, mode: OCRMode? = nil, emitDiff: Bool = false,
                 resolvedFrame: CGRect? = nil) -> (lines: [String], liveTexts: [String], disconnectReason: String?) {
        let raw = captureWindow(exact: requireExactCapture || clip != nil, resolvedFrame: resolvedFrame)
        let capture = raw?.cropped(to: clip)
        let region = clip?.rect(in: raw?.token.frame ?? ax.token.frame)
        if region?.isEmpty == true || (raw != nil && capture == nil) {
            return (["! errors: invalid or empty window clip"], [], nil)
        }
        let fallback = region.map { rect in
            ax.nodes.filter { rect.contains(CGPoint(x: $0.x + $0.w / 2, y: $0.y + $0.h / 2)) }
        } ?? ax.nodes
        let result = performWindowOCRDetailed(
            app: app, capture: capture, fallbackNodes: fallback,
            baselineKey: clip == nil ? stateBaselineKey : nil, previous: snapshots.ocr,
            mode: mode ?? req.ocrMode ?? .auto, emitDiffSummary: emitDiff
        )
        if !MenuBarController.shared.checkStopped() {
            cropRatio = result.snapshot?.cropRatio
            var published = result.snapshot
            if let raw, published?.records.isEmpty == false {
                published?.pixelDigest = raw.pixels(nodes: ax.nodes, title: winTitle)
                published?.windowGeneration = snapshots.generation
            }
            snapshots.ocr = published
            snapshots.pixels = result.snapshot?.token
        }
        return (result.lines, result.liveTexts, result.disconnectReason)
    }

    func currentWindowFrame() -> CGRect {
        let live = liveWindowFrame()
        if live.width > 40 && live.height > 40 {
            return live
        }
        if let f = snapshots.pixels?.frame, f.width > 40, f.height > 40 {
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
        func isContinuityReconnectStep(_ s: StepSpec) -> Bool {
            guard s.effectiveOp == "click" else { return false }
            if s.explicitUidTarget == nil, let nm = s.effectiveName?.lowercased(),
               continuityOverlayActionLabels.contains(nm) {
                return true
            }
            if let uid = s.effectiveUid {
                if let pos = ax.indices[uid],
                   continuityOverlayActionLabels.contains(ax.nodes[pos].label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) {
                    return true
                }
                if canPersistWindowState,
                   let o = snapshots.ocr?.byUid[uid]?.first,
                   continuityOverlayActionLabels.contains(o.label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) {
                    return true
                }
            }
            return false
        }
        let hasMutatingStep = (req.steps ?? []).contains { s in
            let sop = s.effectiveOp
            return sop != "ocr" && sop != "screenshot" && sop != "wait" && sop != "waitForVisualQuiet" && sop != "waitForVisualChange" && sop != "settle" && sop != "snapshot" && sop != "diff"
                && !isContinuityReconnectStep(s)
        }
        let hasOverlay = ax.nodes.contains(where: isContinuityStatusOverlayNode)
        let priorTexts = snapshots.ocr?.records.map(\.label) ?? []
        if hasOverlay || (hasMutatingStep && continuityOverlayStatusReason(from: priorTexts) != nil) {
            if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
            let probe = performWindowOCRDetailed(app: app, capture: captureWindow(exact: requireExactCapture, fresh: true),
                                                 fallbackNodes: ax.nodes, baselineKey: stateBaselineKey)
            let stopped = MenuBarController.shared.checkStopped()
            if stepsList.contains(where: { $0.effectiveUid?.hasPrefix("@o") == true }) {
                snapshots.observe(probe.snapshot, result: stopped ? .stopped : nil)
            } else if !stopped {
                snapshots.ocr = probe.snapshot
            }
            if stopped { return userStoppedErrorMessage }
            if let reason = probe.disconnectReason, hasMutatingStep {
                continuityDisconnectedReason = reason
                ocrOutput.append(contentsOf: probe.lines)
            } else if !probe.liveTexts.isEmpty {
                if hasOverlay { filterOverlays(probe.liveTexts) }
                latestLiveOCRTexts = probe.liveTexts
            }
        }
    }
    func visualDigest() -> Data? {
        cachedCapture = nil
        return captureWindow(exact: true, resolvedFrame: liveWindowFrame())?.pixels(nodes: ax.nodes, title: winTitle)?.content
    }
    let checkVisual = req.expect?.visualChange == true || stepsList.contains {
        ($0.effectiveOp == "expect" || $0.effectiveOp.isEmpty) && $0.expect?.visualChange == true
    }
    let initialPixels = checkVisual ? visualDigest() : nil
    var verification: String?
    var mismatch = false
    var verifiedAX = false
    func verify(_ expectation: NativeExpectation, before: Data?) {
        let start = visualClock()
        let deadline = start + Double(expectation.timeoutMs ?? 3000) / 1000
        var missing = ""
        repeat {
            if MenuBarController.shared.checkStopped() { return }
            var matched = [String]()
            missing = ""
            if let label = expectation.axLabel {
                ax = walk()
                verifiedAX = true
                if ax.nodes.contains(where: { $0.label.contains(label) || $0.value.contains(label) }) {
                    matched.append("axLabel")
                } else { missing = "axLabel" }
            }
            if missing.isEmpty, let text = expectation.ocrText {
                cachedCapture = nil
                let result = readOCR(clip: req.clip, mode: .full, resolvedFrame: liveWindowFrame())
                if result.liveTexts.contains(where: { $0.contains(text) }) {
                    matched.append("ocrText")
                } else { missing = "ocrText" }
            }
            if missing.isEmpty && expectation.visualChange == true {
                if let before, let now = visualDigest(), now != before {
                    matched.append("visualChange")
                } else { missing = "visualChange" }
            }
            let ms = Int((visualClock() - start) * 1000)
            if missing.isEmpty && !matched.isEmpty {
                verification = "# verified ok=true matched=\(matched.joined(separator: "+")) ms=\(ms)"
                return
            }
            let remaining = Int((deadline - visualClock()) * 1000)
            if remaining <= 0 || missing.isEmpty || !interruptibleSleep(ms: min(15, remaining)) {
                mismatch = true
                verification = "# verified ok=false missing=\(missing.isEmpty ? "condition" : missing) ms=\(ms)"
                stepErrors.append("expect mismatch: \(missing)")
                return
            }
        } while true
    }

    if let reason = continuityDisconnectedReason {
        stepErrors.append("Continuity disconnected: \"\(reason)\" — lock the iPhone to reconnect")
    } else if let steps = req.steps, !steps.isEmpty {
        let initRootAttrs = readBatchedAttrs(root)
        let repOrig: (x: Int, y: Int)
        if let frame = snapshots.pixels?.frame {
            repOrig = (Int(frame.origin.x), Int(frame.origin.y))
        } else if continuityMode, let lb = quartzWindowInfo(pid: app.pid, windowID: app.windowID).bounds, lb.width > 40 {
            repOrig = (x: Int(lb.origin.x), y: Int(lb.origin.y))
        } else {
            repOrig = (x: initRootAttrs.x, y: initRootAttrs.y)
        }
        var session: ContinuityHIDSession?
        var hidSession: ContinuityHIDSession {
            if let session { return session }
            let hid = ContinuityHIDSession(app: app, rootWin: root, reportedOrigin: repOrig)
            session = hid
            foregroundHID = true
            return hid
        }
        defer { session?.restore() }
        let firstAction = steps.firstIndex { $0.effectiveOp != "diff" } ?? steps.count
        var watcher = req.abortOnModal != false && firstAction + 1 < steps.count
            ? ModalWatch(root: root, pid: app.pid) : nil
        for (i, step) in steps.enumerated() {
            if mismatch { break }
            if (step.effectiveOp == "expect" || step.effectiveOp.isEmpty), let spec = step.expect {
                verify(spec, before: initialPixels)
                continue
            }
            // A restarted process owns a new UID namespace. Never run a
            // dependent suffix against that process using the old references.
            if pidChanged && step.explicitUidTarget != nil && step.optional != true {
                let line = "# replan_needed at_step=\(i+1)/\(steps.count) completed=\(i) reason=\"stale_target\""
                return ([line] + ax.nodes.map { "+ " + $0.compactLine }).joined(separator: "\n")
            }
            let watchStart = watcher == nil ? 0 : visualClock()
            if i > firstAction, step.effectiveOp != "diff", let modal = watcher?.blockingModal() {
                let checkMs = String(format: "%.3f", (visualClock() - watchStart) * 1000)
                let sheet = walkAXTree(modal, winKey: winKey, token: ax.token, maxElements: 16)
                let targetsSheet = sheet.nodes.contains { node in
                    if let uid = step.effectiveUid { return node.uid == uid }
                    return step.effectiveName?.lowercased() == node.label.lowercased()
                }
                guard targetsSheet && step.x == nil && step.rx == nil && step.index == nil else {
                    snapshots.ax = nil
                    snapshots.subtree = sheet
                    let line = "# replan_needed at_step=\(i+1)/\(steps.count) completed=\(i) reason=\"unexpected_modal\" ms=\(checkMs)"
                    return ([line] + sheet.nodes.map { "+ " + $0.compactLine }).joined(separator: "\n")
                }
                ax = sheet
            }
            if MenuBarController.shared.checkStopped() {
                return userStoppedErrorMessage
            }
            let op = step.effectiveOp
            if op.isEmpty {
                stepErrors.append("step \(i+1): missing 'op' (or 'action') field in step; supported ops: click, longPress, set, move, type, key, scroll, drag, swipe, menu, wait, waitForVisualChange, waitForVisualQuiet, settle, ocr, screenshot")
                continue
            }
            if !continuityMode && (op == "drag" || op == "longPress")
                && (step.allowForegroundFallback ?? req.allowForegroundFallback) != true {
                stepErrors.append("step \(i+1) (\(op)): code=E_BG_POLICY_VIOLATION error=bg_policy_violation allowForegroundFallback=true required")
                continue
            }
            lastExecutedOp = op
            MenuBarController.shared.updateWorkOp(op, agent: workAgent)
            let priorErrors = stepErrors.count
            let before = step.expect?.visualChange == true ? visualDigest() : nil
            var stepDispatchedMutation = false
            defer {
                if session != nil { HeldInputGuard.shared.releaseAll() }
                if stepDispatchedMutation {
                    if #available(macOS 14.0, *) {
                        WindowStreamPool.shared.didMutate(pid: app.pid, windowID: app.windowID)
                    }
                    didMutate = true
                    verifiedAX = false
                    cachedCapture = nil
                    snapshots.generation &+= 1
                    snapshots.pixels = nil
                    blindSpotFailed = false
                }
                if let expectation = step.expect {
                    if stepErrors.count == priorErrors { verify(expectation, before: before) }
                    else { mismatch = true }
                }
            }
            if op == "upload" {
                stepErrors.append("step \(i+1): op 'upload' is only supported on surface=\"web\" via the MV3 extension CDP bridge (DOM.setFileInputFiles)")
                continue
            }
            switch op {
            case "snapshot":
                ax = walk()
                snapshots.pixels = nil
            case "diff":
                break
            case "waitForVisualChange", "waitForVisualQuiet":
                didWait = true
                cachedCapture = nil
                let started = visualClock()
                let timeout = step.timeoutMs ?? (op == "waitForVisualQuiet" ? 3000 : 5000)
                let live = liveWindowIdentity()
                let result: String
                if discovery == nil && !CGPreflightScreenCaptureAccess() {
                    probedScreenRecording = false
                    result = "Screen Recording denied"
                } else if #available(macOS 14.0, *), live.alive, live.token.windowId != kCGNullWindowID {
                    result = WindowStreamPool.shared.wait(pid: app.pid, windowID: live.token.windowId,
                                                         frame: live.token.frame, step: step, clip: step.clip ?? req.clip,
                                                         deadline: started + Double(timeout) / 1000, discovery: discovery)
                } else {
                    result = "window stream unavailable"
                }
                discovery = nil
                let elapsed = (visualClock() - started) * 1000
                visualWaitMs = (visualWaitMs ?? 0) + elapsed
                if result == userStoppedErrorMessage { return result }
                if result.hasPrefix("#") {
                    ocrOutput.append("\(result) ms=\(String(format: "%.1f", elapsed))")
                } else if step.optional != true {
                    stepErrors.append("step \(i+1) (\(op)): \(result)")
                }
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
                let ocrStepRes = readOCR(clip: step.clip ?? req.clip, mode: step.ocrMode, resolvedFrame: liveWindowFrame())
                if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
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
                        } else if let ev = FMUEventPoster.scroll(at: CGPoint(x: resolvedPt.x, y: resolvedPt.y),
                                                                 dx: Int32(dx), dy: Int32(dy)) {
                            FMUEventPoster.post(ev, to: app.pid)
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
                let clip = step.clip ?? req.clip
                let raw = captureWindow(exact: requireExactCapture || clip != nil, resolvedFrame: liveWindowFrame())
                let shot = raw?.cropped(to: clip)
                if raw != nil && shot == nil {
                    stepErrors.append("step \(i+1) (screenshot): invalid or empty window clip")
                    continue
                }
                let shotRes = saveAppWindowScreenshot(app: app, requestedPath: rawShotPath, capture: shot)
                if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
                if let savedPath = shotRes.path {
                    snapshots.pixels = cachedCapture?.token
                    ocrOutput.append("# screenshot path=\"\(savedPath)\" size=\(shotRes.w)x\(shotRes.h)\(shot?.clipHeader ?? "")")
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
                    if let clrIdx = ax.nodes.firstIndex(where: {
                        $0.role == "button" && ($0.label.lowercased() == "clear" || $0.label.lowercased() == "all clear")
                    }), clrIdx < ax.elements.count {
                        if AXUIElementPerformAction(ax.elements[clrIdx], kAXPressAction as CFString) == .success {
                            let cNode = ax.nodes[clrIdx]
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
                        } else if detectDisabledNSOpenPanel(nodes: ax.nodes) != nil,
                                  let cancelIdx = ax.nodes.firstIndex(where: {
                                      $0.role == "button" && ["cancel", "取消"].contains($0.label.lowercased())
                                  }), cancelIdx < ax.elements.count {
                            if AXUIElementPerformAction(ax.elements[cancelIdx], kAXPressAction as CFString) == .success {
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
                        stepDispatchedMutation = postKeyChordToPid(app.pid, chord: chord)
                        if !stepDispatchedMutation && !(step.optional ?? false) {
                            stepErrors.append("step \(i+1): could not send key '\(chord)' with current keyboard layout")
                        }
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
                       let index = ax.indices[cur.uid],
                       ax.token.rejection(at: liveWindowIdentity(), expectedTitle: windowTitle) == nil {
                        let focEl = ax.elements[index]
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
                guard let click = MouseClick(button: step.button ?? "left", clicks: step.clicks ?? 1,
                                             modifiers: step.modifiers ?? []) else {
                    stepErrors.append("step \(i+1): expected button left/right/middle, clicks 1-3 and cmd/shift/opt/ctrl modifiers")
                    continue
                }
                let stepHasExplicitUid = step.explicitUidTarget != nil
                // Re-resolve names after mutations, but keep explicit refs on their original snapshot.
                if !stepHasExplicitUid && step.index == nil && (didMutate || step.effectiveName != nil)
                    && ax.token.generation != generation {
                    ax = walk()
                }
                func validateTarget(_ token: SnapshotToken, point: CGPoint? = nil) -> Bool {
                    let reason = token.rejection(at: liveWindowIdentity(), expectedTitle: windowTitle, point: point)
                    guard let reason else { return true }
                    if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1) (\(op)): stale window target (\(reason)); call app.snapshot() to refresh - no click/keystroke attempted")
                    }
                    return false
                }
                func backgroundClick(_ x: Int, _ y: Int, token: SnapshotToken, element: AXUIElement? = nil) -> Bool {
                    let before = clickAXDigest(element ?? root)
                    let patch = element == nil ? captureWindow(exact: true, fresh: true).flatMap { clickPixels($0, x: x, y: y) } : nil
                    guard validateTarget(token, point: CGPoint(x: x, y: y)) else { return false }
                    let result = postBackgroundClickToPid(app.pid, window: token, x: x, y: y, click: click) {
                        if let before, let after = clickAXDigest(element ?? root), before != after { return true }
                        if generation != token.generation && ax.token == token && walk().nodes != ax.nodes { return true }
                        guard let patch, let fresh = captureAppWindowCGImage(app: app, generation: generation, requireExactWindow: true, useStream: false),
                              fresh.token.boundsHash == token.boundsHash,
                              let after = clickPixels(fresh, x: x, y: y) else { return false }
                        return patch != after
                    }
                    cachedCapture = nil
                    switch result {
                    case .success: return true
                    case .stopped: break
                    case .noop:
                        stepErrors.append("step \(i+1) (\(op)): code=E_BG_CLICK_NOOP error=bg_click_noop")
                    case .failed:
                        stepErrors.append("step \(i+1) (\(op)): failed to create background mouse events")
                    }
                    return false
                }
                let coordinateToken = snapshots.pixels ?? ax.token
                let coordPoint: (x: Int, y: Int)?
                if let rx = step.rx, let ry = step.ry {
                    coordPoint = resolveRelativePoint(frame: coordinateToken.frame, rx: rx, ry: ry)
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
                    guard validateTarget(coordinateToken, point: CGPoint(x: cx, y: cy)) else { continue }
                    let hitIdx = ax.token == coordinateToken ? ax.nodes.firstIndex(where: { n in
                        n.w > 0 && n.h > 0 && cx >= n.x && cx <= (n.x + n.w) && cy >= n.y && cy <= (n.y + n.h)
                    }) : nil
                    let hitNode = hitIdx.map { ax.nodes[$0] }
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
                    if !continuityMode && click.isPlain {
                        if let hIdx = hitIdx, hIdx < ax.elements.count {
                            let hitEl = ax.elements[hIdx]
                            if AXUIElementPerformAction(hitEl, kAXPressAction as CFString) == .success
                                || AXUIElementPerformAction(hitEl, kAXConfirmAction as CFString) == .success {
                                clickedViaAX = true
                                stepDispatchedMutation = true
                            }
                        }
                        if !clickedViaAX {
                            let appEl = AXUIElementCreateApplication(app.pid)
                            var hitRef: AXUIElement?
                            var hitWindow = kCGNullWindowID
                            if AXUIElementCopyElementAtPosition(appEl, Float(cx), Float(cy), &hitRef) == .success,
                               let hitEl = hitRef, _AXUIElementGetWindow(hitEl, &hitWindow) == .success,
                               hitWindow == coordinateToken.windowId {
                                if AXUIElementPerformAction(hitEl, kAXPressAction as CFString) == .success
                                    || AXUIElementPerformAction(hitEl, kAXConfirmAction as CFString) == .success {
                                    clickedViaAX = true
                                    stepDispatchedMutation = true
                                }
                            }
                        }
                    }
                    if !clickedViaAX {
                        if continuityMode && click.isPlain {
                            hidSession.click(x: cx, y: cy)
                            stepDispatchedMutation = true
                        } else {
                            stepDispatchedMutation = backgroundClick(cx, cy, token: coordinateToken)
                        }
                    }
                    continue
                }
                var targetEl: AXUIElement?
                var targetNode: NodeRecord?
                if let uid = step.effectiveUid, uid.hasPrefix("@a") {
                    if !hasQuery, ax.indices[uid] == nil, let tree = snapshots.subtree,
                       let pos = tree.indices[uid] {
                        guard validateTarget(tree.token) else { continue }
                        targetEl = tree.elements[pos]
                        targetNode = tree.nodes[pos]
                    }
                    // A filtered query can expose a node absent from the last full tree.
                    if targetEl == nil && ax.indices[uid] == nil && ax.token.generation == generation {
                        let refreshed = walk()
                        if refreshed.token == ax.token { ax = refreshed }
                    }
                    if let pos = ax.indices[uid] {
                        targetEl = ax.elements[pos]
                        targetNode = ax.nodes[pos]
                    }
                } else if !stepHasExplicitUid, let idx = step.index, idx >= 1 {
                    if idx <= ax.elements.count {
                        targetEl = ax.elements[idx - 1]
                        targetNode = ax.nodes[idx - 1]
                    }
                } else if !stepHasExplicitUid, step.effectiveName != nil {
                    let matchWinFrame = (initRootAttrs.w > 40 && initRootAttrs.h > 40)
                        ? CGRect(x: initRootAttrs.x, y: initRootAttrs.y, width: initRootAttrs.w, height: initRootAttrs.h)
                        : liveWindowFrame()
                    func matchInCurrentNodes() -> (AXUIElement, NodeRecord)? {
                        if let pos = step.matchIndex(in: ax.nodes, frame: matchWinFrame, title: winTitle), pos < ax.elements.count {
                            return (ax.elements[pos], ax.nodes[pos])
                        }
                        return nil
                    }
                    if let found = matchInCurrentNodes() {
                        targetEl = found.0
                        targetNode = found.1
                    } else {
                        ax = walk()
                        if continuityMode && ax.nodes.contains(where: isContinuityStatusOverlayNode) {
                            let liveTexts = latestLiveOCRTexts.isEmpty
                                ? (snapshots.ocr?.records.map(\.label) ?? []) : latestLiveOCRTexts
                            if !liveTexts.isEmpty { filterOverlays(liveTexts) }
                        }
                        if let found = matchInCurrentNodes() {
                            targetEl = found.0
                            targetNode = found.1
                        }
                    }
                }

                if targetEl == nil {
                    if !AXIsProcessTrusted() {
                        return "Error: macOS Accessibility permission not granted (AXIsProcessTrusted=false) for fmu-ax (pid=\(getpid())); grant Accessibility to the host app (e.g. Devin.app / Antigravity.app) in System Settings > Privacy & Security > Accessibility"
                    }
                    let uid = step.effectiveUid.flatMap { $0.hasPrefix("@o") ? $0 : nil }
                    let name = stepHasExplicitUid ? nil : step.effectiveName
                    var blind: (reason: String, chrome: Int)?
                    var ocr = snapshots.ocr
                    var result: OCRTargetMatch = .notFound
                    defer {
                        if blind != nil && !stepDispatchedMutation {
                            snapshots.observe(ocr, result: result)
                        }
                    }
                    func resolve(_ capture: () -> OCRSnapshot?) -> OCRTargetMatch {
                        resolveOCRTarget(snapshot: capture, uid: uid, name: name, allowSubstring: continuityMode,
                                         expectedTitle: windowTitle, isStopped: MenuBarController.shared.checkStopped,
                                         readLive: liveWindowIdentity)
                    }
                    if uid != nil {
                        result = resolve { ocr }
                    } else if continuityMode, req.ocr != false, let name, !name.isEmpty {
                        result = resolve { ocr }
                        switch result {
                        case .stale, .notFound:
                            if CGPreflightScreenCaptureAccess() {
                                result = resolve {
                                    let fresh = performWindowOCRDetailed(
                                        app: app, capture: captureWindow(exact: true, fresh: true),
                                        fallbackNodes: ax.nodes, baselineKey: stateBaselineKey
                                    )
                                    ocr = fresh.snapshot
                                    latestLiveOCRTexts = fresh.liveTexts
                                    if let reason = fresh.disconnectReason {
                                        continuityDisconnectedReason = reason
                                        ocrOutput.append(contentsOf: fresh.lines)
                                    }
                                    return ocr
                                }
                                if result == .stopped { return userStoppedErrorMessage }
                                snapshots.ocr = ocr
                                if let reason = continuityDisconnectedReason {
                                    stepErrors.append("step \(i+1) (\(op)): Continuity disconnected: \"\(reason)\" — lock the iPhone to reconnect")
                                    break
                                }
                            }
                        default: break
                        }
                    } else if let name, !name.isEmpty,
                              case .axBlind(let reason, let chrome, _) = classifyAXSurface(
                                nodes: ax.nodes, winFrame: ax.token.frame, winTitle: winTitle,
                                axTrusted: true, prunedBrowserWebArea: skipWebArea && ax.prunedWebArea,
                                continuityMode: continuityMode
                              ) {
                        blindSpotAttempted = true
                        let previousFailure = blindSpotFailed
                        blindSpotFailed = true
                        guard op == "click" else {
                            if !(step.optional ?? false) {
                                stepErrors.append(formatUnsupportedBlindSpotOpError(
                                    stepIndex: i + 1, op: op, requestedTarget: name, blindReason: reason, chromeNodeCount: chrome
                                ))
                            }
                            continue
                        }
                        let cause: BlindSpotFailureCause?
                        if previousFailure {
                            cause = .duplicateAttemptSuppressed
                        } else if req.ocr == false {
                            cause = .ocrDisabledByRequest
                        } else {
                            let allowed = CGPreflightScreenCaptureAccess()
                            probedScreenRecording = allowed
                            cause = allowed ? nil : .screenRecordingDenied
                        }
                        if let cause {
                            if !(step.optional ?? false) {
                                stepErrors.append(formatBlindSpotStepError(
                                    stepIndex: i + 1, op: op, requestedTarget: name, blindReason: reason,
                                    chromeNodeCount: chrome, cause: cause, ocrCount: 0
                                ))
                            }
                            continue
                        }
                        // Only fresh pixels from the selected window can authorize a blind click.
                        blind = (reason, chrome)
                        let baseline = captureAppWindowCGImage(app: app, generation: generation, requireExactWindow: true,
                                                               useStream: false, permitted: true)
                        cachedCapture = baseline
                        ocr = performWindowOCRDetailed(app: app, capture: baseline, preferAccurate: containsNonASCII(name)).snapshot
                        ocr?.pixelDigest = baseline?.pixels(nodes: ax.nodes, title: winTitle)
                        ocr?.windowGeneration = snapshots.generation
                        result = resolve { ocr }
                    }

                    // A process-wide AX notification can arrive during Vision or
                    // capture. Recheck the exact window before dispatch, but
                    // never revive references invalidated by a local mutation.
                    switch result {
                    case .matched where !continuityMode && op == "click",
                         .stale("mutated_since_ocr") where !continuityMode && op == "click":
                        if let recognized = ocr, recognized.windowGeneration == snapshots.generation,
                           let current = captureAppWindowCGImage(app: app, generation: generation,
                                                                 requireExactWindow: true, useStream: false),
                           let checked = current.revalidated(recognized, generation: generation) {
                            cachedCapture = WindowCapture(image: current.image, token: checked.token)
                            ocr = checked
                            result = resolve { ocr }
                            if case .matched(let node) = result, let pixels = checked.pixelDigest,
                               CGFloat(node.y) < checked.token.frame.minY + pixels.top,
                               recognized.pixelDigest?.title != pixels.title {
                                result = .stale("mutated_since_ocr")
                            }
                        } else {
                            result = .stale("mutated_since_ocr")
                        }
                    default: break
                    }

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
                                return true
                            }
                            if !continuityMode && !rootIsMain {
                                if !(step.optional ?? false) {
                                    stepErrors.append("step \(i+1) (set): OCR target \(rec.uid) refused on non-main window \"\(winTitle)\" because CGEvent.postToPid routes keys to AXMainWindow - no click/keystroke attempted")
                                }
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
                                guard let token = ocr?.token, backgroundClick(vx, vy, token: token) else { return true }
                                postBatchedUnicodeTextToPid(app.pid, text: val)
                                stepDispatchedMutation = true
                            }
                        } else {
                            recordAgentCursor(uid: rec.uid, label: rec.label, x: vx, y: vy, lastOp: op)
                            if op == "click" {
                                if continuityMode && click.isPlain {
                                    hidSession.click(x: vx, y: vy)
                                    stepDispatchedMutation = true
                                } else if let token = ocr?.token {
                                    stepDispatchedMutation = backgroundClick(vx, vy, token: token)
                                }
                            } else if op == "longPress" {
                                hidSession.longPress(x: vx, y: vy, durationMs: step.effectiveDurationMs ?? 650)
                                stepDispatchedMutation = true
                            }
                        }
                        if blind != nil && stepDispatchedMutation {
                            batchRecoveredViaBlindClick = true
                            let targetDesc = step.effectiveName ?? rec.uid
                            ocrOutput.append("# ocr_recovery op=click target=\"\(targetDesc)\" pos=(\(vx),\(vy)) source=vision_window_ocr")
                        }
                        return true
                    }

                    let error: String?
                    switch result {
                    case .stopped:
                        return userStoppedErrorMessage
                    case .matched(let rec):
                        if !executeMatchedOCR(rec) { return userStoppedErrorMessage }
                        continue
                    case .stale(let reason):
                        if let uid {
                            error = formatStaleOCRTargetError(stepIndex: i + 1, op: op, uid: uid, reason: reason)
                        } else {
                            error = formatLiveRecheckError(stepIndex: i + 1, op: op, target: name ?? "", reason: reason)
                        }
                    case .ambiguous(let query, let matches):
                        error = formatAmbiguousOCRError(stepIndex: i + 1, op: op, query: query, matches: matches, includeUid: blind == nil)
                    case .outOfBounds(let rec):
                        error = formatOutOfBoundsOCRError(stepIndex: i + 1, op: op, rec: rec)
                    case .notFound:
                        let count = ocr?.records.count ?? 0
                        if let uid {
                            error = "step \(i+1) (\(op)): OCR target \(uid) not found in current OCR snapshot (count=\(count)); call app.ocr() to inspect @oN targets - no click/keystroke attempted"
                        } else if let blind {
                            error = formatBlindSpotStepError(
                                stepIndex: i + 1, op: op, requestedTarget: name ?? "", blindReason: blind.reason,
                                chromeNodeCount: blind.chrome, cause: ocr == nil ? .captureUnavailable : (count == 0 ? .visionNoText : .ocrTargetNotFound),
                                ocrCount: count
                            )
                        } else {
                            error = nil
                        }
                    }
                    if let error {
                        if !(step.optional ?? false) { stepErrors.append(error) }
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
                        } else if skipWebArea && ax.prunedWebArea {
                            stepErrors.append("step \(i+1): target not found (\(requestedTarget)) — AXWebArea is pruned on browser apps; use surface=\"web\" / cua.listTabs() for page DOM or pass fullPage=true")
                        } else {
                            stepErrors.append("step \(i+1): target not found (\(requestedTarget))")
                        }
                    }
                    continue
                }
                func refreshAXTarget() -> Bool {
                    let token = ax.token
                    ax = walk()
                    guard token == ax.token, let uid = targetNode?.uid, let pos = ax.indices[uid] else {
                        if !(step.optional ?? false) {
                            stepErrors.append("step \(i+1): target not found (\(targetNode?.uid ?? ""))")
                        }
                        return false
                    }
                    el = ax.elements[pos]
                    targetNode = ax.nodes[pos]
                    return validateTarget(ax.token)
                }
                if op == "longPress" {
                    if MenuBarController.shared.checkStopped() {
                        return userStoppedErrorMessage
                    }
                    let attrs = readBatchedAttrs(el)
                    let vx = attrs.w > 0 ? attrs.x + attrs.w / 2 : (targetNode.map { $0.x + $0.w / 2 } ?? 0)
                    let vy = attrs.h > 0 ? attrs.y + attrs.h / 2 : (targetNode.map { $0.y + $0.h / 2 } ?? 0)
                    if vx > 0 || vy > 0 {
                        guard validateTarget(ax.token, point: CGPoint(x: vx, y: vy)) else { continue }
                        hidSession.longPress(x: vx, y: vy, durationMs: step.effectiveDurationMs ?? 650)
                        stepDispatchedMutation = true
                    } else if !(step.optional ?? false) {
                        stepErrors.append("step \(i+1) (longPress): target has no screen bounds")
                    }
                    continue
                }

                guard validateTarget(ax.token) else { continue }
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
                           let disabledOpen = detectDisabledNSOpenPanel(nodes: ax.nodes),
                           disabledOpen.uid == rec.uid {
                            if !(step.optional ?? false) {
                                stepErrors.append("step \(i+1): native NSOpenPanel '\(rec.label)' button (\(rec.uid)) is disabled by macOS TCC/AppKit for synthetic AX selection; press key 'escape' to dismiss and use surface=\"web\" step {\"op\": \"upload\", \"uid\": \"...\", \"files\": [...]} via CDP DOM.setFileInputFiles")
                            }
                            continue
                        }
                    }
                    if !click.isPlain {
                        guard let rec = targetNode, rec.w > 0, rec.h > 0 else {
                            if !(step.optional ?? false) { stepErrors.append("step \(i+1) (click): target has no screen bounds") }
                            continue
                        }
                        stepDispatchedMutation = backgroundClick(rec.x + rec.w / 2, rec.y + rec.h / 2, token: ax.token, element: el)
                        continue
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
                            let point = CGPoint(x: rec.x + rec.w / 2, y: rec.y + rec.h / 2)
                            stepDispatchedMutation = backgroundClick(Int(point.x), Int(point.y), token: ax.token, element: el)
                            continue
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
                    stepErrors.append("step \(i+1): unsupported op '\(op)'; supported ops: click, longPress, set, move, type, key, scroll, drag, swipe, menu, wait, waitForVisualChange, waitForVisualQuiet, settle, ocr, screenshot")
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
    let useDiff = !hasQuery && req.full != true && !hasSnapshotStep && (req.observe == "diff" || (req.diff ?? (hasDiffStep || hadBaseline)))

    if let expectation = req.expect, stepErrors.isEmpty {
        verify(expectation, before: initialPixels)
        if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
    }
    func refreshAfterInput() -> AXSnapshot {
        if verifiedAX && ax.token.generation == generation { return ax }
        guard canPersistWindowState && !hasQuery else { return walk() }
        let dirty = state.consumeDirtyState(app.pid)
        guard !dirty.structural, !dirty.hashes.isEmpty else { return walk() }
        let token = SnapshotToken(windowId: app.windowID, frame: liveWindowFrame(), generation: snapshots.generation &+ dirty.seq)
        guard token.boundsHash == ax.token.boundsHash,
              let nodes = refreshDirtyLeavesInPlace(nodes: ax.nodes, elements: ax.elements,
                                                     dirtyHashes: dirty.hashes, refreshValueBearers: true)
        else { return walk() }
        return AXSnapshot(token: token, nodes: nodes, elements: ax.elements, prunedWebArea: ax.prunedWebArea,
                          visited: ax.visited, truncated: ax.truncated)
    }
    var newCrc: String
    if didMutate {
        guard let settled = settleAndWalkAXTree(prevCrc: prevCrc, shouldSettle: (req.settle ?? true) && !verifiedAX,
                                              walk: refreshAfterInput),
              !MenuBarController.shared.checkStopped() else { return userStoppedErrorMessage }
        ax = settled.snapshot
        newCrc = settled.crc
        if let disabledOpen = detectDisabledNSOpenPanel(nodes: ax.nodes),
           !stepErrors.contains(where: { $0.contains("NSOpenPanel") }) {
            stepErrors.append("native NSOpenPanel file sheet detected with disabled '\(disabledOpen.label)' button (\(disabledOpen.uid)) — macOS TCC blocks synthetic AX file-panel confirmation; press key 'escape' to dismiss and use surface=\"web\" step {\"op\": \"upload\", \"uid\": \"...\", \"files\": [...]} via CDP DOM.setFileInputFiles")
        }
    } else {
        if didWait && !isPureScreenshotOnly {
            if visualWaitOnly { state.pendingLazyWalk.remove(app.pid) }
            ax = walk()
            if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
        }
        newCrc = crc32(ax.nodes.map { $0.compactLine }.joined(separator: "\n"))
    }

    let shouldAutoEmptyOCR = !isPureScreenshotOnly
        && (ax.nodes.isEmpty || continuityMode)
        && ocrOutput.isEmpty && visualWaitMs == nil
        && !hasQuery
        && req.ocr != false
        && !blindSpotAttempted
        && !blindSpotFailed
    let needsRootAttrs = didMutate || hasSteps || req.ocr == true || shouldAutoEmptyOCR || ax.token.frame.width <= 40 || ax.token.frame.height <= 40
    let rootAttrs = needsRootAttrs ? readBatchedAttrs(root) : FastAXAttrs(x: Int(ax.token.frame.minX), y: Int(ax.token.frame.minY), w: Int(ax.token.frame.width), h: Int(ax.token.frame.height))
    if req.ocr == true || shouldAutoEmptyOCR {
        if didMutate && continuityMode {
            if !interruptibleSleep(ms: 220) {
                return userStoppedErrorMessage
            }
        }
        if MenuBarController.shared.checkStopped() {
            return userStoppedErrorMessage
        }
        let ocrRes = readOCR(clip: req.clip, emitDiff: req.ocr != true && useDiff,
                             resolvedFrame: windowFrame(rootAttrs, app.windowID))
        if MenuBarController.shared.checkStopped() { return userStoppedErrorMessage }
        ocrOutput.append(contentsOf: ocrRes.lines)
        if !ocrRes.liveTexts.isEmpty {
            latestLiveOCRTexts = ocrRes.liveTexts
        }
        if let reason = ocrRes.disconnectReason {
            continuityDisconnectedReason = reason
        }
    } else if continuityMode && canPersistWindowState && latestLiveOCRTexts.isEmpty {
        latestLiveOCRTexts = snapshots.ocr?.records.map(\.label) ?? []
    }

    if continuityMode && !latestLiveOCRTexts.isEmpty && ax.nodes.contains(where: isContinuityStatusOverlayNode) {
        filterOverlays(latestLiveOCRTexts)
        newCrc = crc32(ax.nodes.map { $0.compactLine }.joined(separator: "\n"))
    }
    if canPersistWindowState && !isPureScreenshotOnly && !hasQuery {
        snapshots.ax = ax
        if snapshots.subtree?.token != ax.token { snapshots.subtree = nil }
        if fullRead && req.ocr != true && !shouldAutoEmptyOCR { snapshots.pixels = nil }
    }

    if req.rootUid != nil { snapshots.subtree = ax }
    if canPersistWindowState && !isPureScreenshotOnly && shouldUpdateWindowBaseline(
        hasQuery: hasQuery,
        currentNodesEmpty: ax.nodes.isEmpty,
        continuityMode: continuityMode,
        hasLiveOCR: !latestLiveOCRTexts.isEmpty
    ) {
        state.windowBaselines[baselineKey] = ax.nodes
        state.windowCrc[baselineKey] = newCrc
    }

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
        nodes: ax.nodes,
        cursor: state.agentCursors[agentId],
        forceCapture: didMutate,
        agent: workAgent
    )

    let elapsedMs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1_000_000.0
    let headerFrame = snapshots.pixels?.frame ?? winBounds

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
    header += " els=\(ax.nodes.count) crc=\(newCrc) obs=\(state.currentPidSeq(app.pid)) ms=\(String(format: "%.1f", elapsedMs))"
    header += captureMetrics
    if let cropRatio { header += " ocr_crop_ratio=\(String(format: "%.5f", cropRatio))" }
    if let visualWaitMs { header += " visual_wait_ms=\(String(format: "%.2f", visualWaitMs))" }
    if foregroundHID { header += " foreground_hid=true" }
    if !stepErrors.isEmpty { header += HeldInputGuard.shared.receipt }
    header += ax.traversalHeader
    if let uid = req.rootUid { header += " rootUid=\(uid)" }
    if req.bounds == true || continuityMode || req.clip != nil || stepsList.contains(where: { $0.clip != nil }) {
        header += " frame=\(Int(headerFrame.minX)),\(Int(headerFrame.minY)),\(Int(headerFrame.width)),\(Int(headerFrame.height))"
    }
    if stepErrors.isEmpty && continuityDisconnectedReason == nil && !foregroundHID {
        if req.observe == "verify", let verification { return verification }
        if req.observe == "header" { return header + (verification.map { "\n" + $0 } ?? "") }
    }
    if let verification, !mismatch || verification.hasPrefix("# verified ok=false") { out.append(verification) }
    if isFirstDoc || (req.showDocs == true) {
        header += "\n# api: click(uid|name|x,y|rx=,ry=,button?,clicks?,modifiers?), longPress(uid|name|x,y|rx=,ry=,ms?), set(uid|name,value), move(uid|name|x,y|rx=,ry=), type(value), key(chord), scroll(dir|dy?,x=,y= or rx=,ry=,count?), snapshot(rootUid?) for full AX, diff() for changes, swipe(dir|x1,y1,x2,y2,count?), menu([path]), waitForVisualChange(timeoutMs?,clip?,minChangedPx?), waitForVisualQuiet(quietMs?,timeoutMs?,clip?), ocr(clip?,ocrMode?), screenshot(path?,clip?)"
    }
    out.append(header)
    if skipWebArea && ax.prunedWebArea {
        out.append("# web_area: pruned (use surface=\"web\" / cua.listTabs() for page DOM, or pass fullPage=true to include AXWebArea)")
    }
    if !isPureScreenshotOnly && !hasQuery {
        let finalFrame = (rootAttrs.w > 40 && rootAttrs.h > 40)
            ? CGRect(x: rootAttrs.x, y: rootAttrs.y, width: rootAttrs.w, height: rootAttrs.h)
            : CGRect.zero
        let finalCoverage = classifyAXSurface(
            nodes: ax.nodes,
            winFrame: finalFrame,
            winTitle: winTitle,
            axTrusted: true,
            prunedBrowserWebArea: skipWebArea && ax.prunedWebArea,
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
            let delta = computeUidDiff(oldNodes: prevNodes, newNodes: ax.nodes)
            nodeLines.append(contentsOf: delta.isEmpty ? ["= unchanged (crc=\(newCrc))"] : delta)
        }
    } else {
        nodeLines = ax.nodes.map { $0.compactLine }
    }
    if req.bounds == true {
        nodeLines = appendNodeBoxes(nodeLines, nodes: ax.nodes + prevNodes)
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

let canonicalAxSocketPath = "/tmp/fmu-ax.sock"
let defaultSocketPath = ProcessInfo.processInfo.environment["FMU_AX_SOCK"] ?? canonicalAxSocketPath

func isCanonicalAxSocket(_ socketPath: String) -> Bool {
    let norm = (socketPath as NSString).standardizingPath
    return norm == canonicalAxSocketPath || norm == "/private\(canonicalAxSocketPath)"
}

func shouldAttachStatusItem(socketPath: String) -> Bool {
    let env = ProcessInfo.processInfo.environment
    if env["FMU_MENUBAR"] == "0" || env["PYTEST_CURRENT_TEST"] != nil {
        return false
    }
    return isCanonicalAxSocket(socketPath)
}

private var _daemonLockFd: Int32 = -1
private var _parentExitWatchSource: DispatchSourceProcess?

private func acquireDaemonSingletonLock(socketPath: String) -> Int32 {
    let lockPath = "\(socketPath).lock"
    let fd = open(lockPath, O_CREAT | O_RDWR, 0o644)
    guard fd >= 0 else {
        fputs("Failed to open daemon lock \(lockPath)\n", stderr)
        exit(1)
    }
    var locked = false
    for _ in 0..<25 {
        if flock(fd, LOCK_EX | LOCK_NB) == 0 {
            locked = true
            break
        }
        if errno != EWOULDBLOCK && errno != EAGAIN {
            break
        }
        usleep(20_000)
    }
    if !locked {
        close(fd)
        exit(0)
    }
    _ = ftruncate(fd, 0)
    _ = lseek(fd, 0, SEEK_SET)
    let pidLine = "\(getpid())\n"
    _ = pidLine.withCString { ptr in
        write(fd, ptr, strlen(ptr))
    }
    return fd
}

private func installParentDeathWatchdog(socketPath: String) {
    guard !isCanonicalAxSocket(socketPath) else { return }
    let env = ProcessInfo.processInfo.environment
    let watchPid: pid_t
    if let raw = env["FMU_PARENT_PID"], let parsed = Int32(raw), parsed > 1 {
        watchPid = parsed
    } else if env["PYTEST_CURRENT_TEST"] != nil, getppid() > 1 {
        watchPid = getppid()
    } else {
        return
    }
    let src = DispatchSource.makeProcessSource(
        identifier: watchPid,
        eventMask: .exit,
        queue: .global(qos: .utility)
    )
    src.setEventHandler {
        HeldInputGuard.shared.releaseAll(terminating: true)
        unlink(socketPath)
        _exit(0)
    }
    _parentExitWatchSource = src
    src.resume()
    if kill(watchPid, 0) != 0 && errno == ESRCH {
        unlink(socketPath)
        _exit(0)
    }
}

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
    _daemonLockFd = acquireDaemonSingletonLock(socketPath: socketPath)
    installParentDeathWatchdog(socketPath: socketPath)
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
    HeldInputGuard.shared.registerDaemonSocket(socketPath)

    let menuBarEnabled = ProcessInfo.processInfo.environment["FMU_MENUBAR"] != "0"
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    if menuBarEnabled { MenuBarController.shared.setup(socketPath: socketPath) }

    let acceptQueue = DispatchQueue(label: "fmu.daemon.accept", qos: .userInteractive)
    acceptQueue.async {
        while true {
            let clientFd = accept(serverFd, nil, nil)
            if clientFd < 0 { continue }
            DispatchQueue.global(qos: .userInteractive).async {
                defer { close(clientFd) }
                var pending = Data()
                var buf = [UInt8](repeating: 0, count: 8192)
                var eof = false
                while true {
                    while !eof && !pending.contains(UInt8(ascii: "\n")) {
                        let n = read(clientFd, &buf, buf.count)
                        if n <= 0 {
                            eof = true
                            break
                        }
                        pending.append(buf, count: n)
                    }
                    let lineData: Data
                    if let nlIdx = pending.firstIndex(of: UInt8(ascii: "\n")) {
                        lineData = pending.subdata(in: pending.startIndex..<nlIdx)
                        pending.removeSubrange(pending.startIndex...nlIdx)
                    } else if !pending.isEmpty {
                        lineData = pending
                        pending.removeAll(keepingCapacity: true)
                    } else {
                        break
                    }
                    let trimmed = String(data: lineData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                    if trimmed.isEmpty {
                        if eof && pending.isEmpty { break }
                        continue
                    }
                    var keepAlive = false
                    let resp: String
                    if let cleanData = trimmed.data(using: .utf8) {
                        switch decodeBatchRequestOrError(cleanData) {
                        case .ok(let req):
                            keepAlive = (req.keepAlive == true)
                            resp = executeRequest(req)
                        case .err(let errMsg):
                            resp = errMsg
                        }
                    } else {
                        resp = "Error: invalid JSON request"
                    }
                    let payloadStr = keepAlive ? (resp.replacingOccurrences(of: "\n", with: " ") + "\n") : resp
                    let outBytes = Array(payloadStr.utf8)
                    var written = 0
                    var writeFailed = false
                    while written < outBytes.count {
                        let w = outBytes.withUnsafeBytes { rawBuf -> Int in
                            guard let base = rawBuf.baseAddress else { return -1 }
                            return write(clientFd, base.advanced(by: written), outBytes.count - written)
                        }
                        if w <= 0 {
                            writeFailed = true
                            break
                        }
                        written += w
                    }
                    if writeFailed || !keepAlive {
                        break
                    }
                }
            }
        }
    }

    app.run()
    exit(0)
}

HeldInputGuard.shared.installExitHandlers()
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
