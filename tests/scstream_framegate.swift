// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

func simulatedCaptureAccess() -> Bool { false }

let screen = CGRect(x: -900, y: 45, width: 640, height: 400)
let target = TargetApp(pid: getpid(), name: "Canvas", windowID: 41)
let smallEdit = CGRect(x: 300, y: 205, width: 10, height: 10)
let otherEdit = CGRect(x: 935, y: 605, width: 12, height: 12)

func pixels(_ edits: [CGRect] = [], text: String? = nil) -> CVPixelBuffer {
    var buffer: CVPixelBuffer?
    let rc = CVPixelBufferCreate(nil, 1280, 800, kCVPixelFormatType_32BGRA, nil, &buffer)
    precondition(rc == 0)
    let b = buffer!
    CVPixelBufferLockBaseAddress(b, [])
    defer { CVPixelBufferUnlockBaseAddress(b, []) }
    let ctx = CGContext(data: CVPixelBufferGetBaseAddress(b), width: 1280, height: 800,
                        bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(b),
                        space: CGColorSpaceCreateDeviceRGB(),
                        bitmapInfo: CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue)!
    ctx.setFillColor(gray: 1, alpha: 1)
    ctx.fill(CGRect(x: 0, y: 0, width: 1280, height: 800))
    ctx.setFillColor(gray: 0, alpha: 1)
    for box in edits {
        ctx.fill(CGRect(x: box.minX, y: 800 - box.maxY, width: box.width, height: box.height))
    }
    if let text {
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: false)
        for (i, label) in ["Account", text, "Delivery"].enumerated() where !label.isEmpty {
            (label as NSString).draw(at: NSPoint(x: 140, y: 620 - i * 230),
                                     withAttributes: [.font: NSFont.systemFont(ofSize: 44),
                                                      .foregroundColor: NSColor.black])
        }
        NSGraphicsContext.restoreGraphicsState()
    }
    return b
}

let frames = VisualFrames(frame: screen)
func submit(_ buffer: CVPixelBuffer) {
    frames.receive(buffer, at: visualClock())
}
func latest() -> WindowCapture {
    frames.latestFrame(generation: 3, windowID: 41, maxAgeMs: 5000)!
}

switch CommandLine.arguments[1] {
case "grid":
    precondition(FrameGate.cols == 256 && FrameGate.rows == 160)
    var gate = FrameGate()
    let white = pixels()
    precondition(gate.sample(white)!.changedRect == CGRect(x: 0, y: 0, width: 1280, height: 800))
    precondition(gate.sample(white) == nil)
    let first = gate.sample(pixels([smallEdit]))!
    precondition(first.changedRect == smallEdit && first.changedPixels == 100)
    let next = gate.sample(pixels([smallEdit, otherEdit]))!
    precondition(next.changedRect.intersects(otherEdit) && next.changedRect.width <= 15 && next.changedRect.height <= 15)
    let outside = gate.sample(white, clip: CGRect(x: 510, y: 300, width: 100, height: 100))!
    precondition(outside.changedPixels == 0 && outside.clippedRect.isNull)
case "history":
    submit(pixels())
    let initial = latest().history!.stamp
    submit(pixels([smallEdit]))
    submit(pixels([smallEdit, otherEdit]))
    var history = latest().history!
    let dirty = history.accumulatedDirtyRect(since: initial)!
    precondition(dirty.minX == 150 && dirty.maxX >= 470 && dirty.maxY >= 307)
    precondition(history.accumulatedDirtyRect(since: history.stamp)!.isNull)
    precondition(history.accumulatedDirtyRect(since: FrameHistory().stamp) == nil)
    for _ in 0..<65 { history.advance(smallEdit) }
    precondition(history.accumulatedDirtyRect(since: initial) == nil)
    frames.invalidate()
    precondition(frames.latestFrame(generation: 3, windowID: 41, maxAgeMs: 250) == nil)
    frames.receive(pixels(), at: visualClock() - 1)
    precondition(frames.latestFrame(generation: 3, windowID: 41, maxAgeMs: 250) == nil)
case "ocr":
    submit(pixels(text: "Pending"))
    let initial = performWindowOCRDetailed(app: target, capture: latest(), baselineKey: "a").snapshot!
    precondition(initial.records.count == 3, "\(initial.records)")
    submit(pixels(text: "Delivered"))
    let image = latest()
    let delta = performWindowOCRDetailed(app: target, capture: image, baselineKey: "a", previous: initial)
    let full = performWindowOCRDetailed(app: target, capture: image, baselineKey: "a", previous: initial, mode: .full)
    precondition(delta.liveTexts.sorted() == full.liveTexts.sorted() && delta.liveTexts.contains("Delivered"),
                 "\(delta.lines) vs \(full.lines)")
    let updated = delta.snapshot!
    precondition(updated.cropRatio > 0 && updated.cropRatio < 0.25 && full.snapshot!.cropRatio == 1)
    precondition(delta.lines.count == 2 && delta.lines[1].hasPrefix("~ @ocr"))
    for old in initial.records where old.label != "Pending" {
        precondition(updated.byUid[old.uid]?.first == old)
    }
    let revised = updated.records.first { $0.label == "Delivered" }!
    let reference = full.snapshot!.records.first { $0.label == "Delivered" }!
    precondition(abs(revised.x - reference.x) <= 5 && abs(revised.y - reference.y) <= 5)
    let auto = performWindowOCRDetailed(app: target, capture: image, baselineKey: "a", previous: updated)
    precondition(auto.snapshot!.cropRatio == 0 && auto.lines.contains(where: { $0.contains("Delivered") }))
    let same = performWindowOCRDetailed(app: target, capture: image, baselineKey: "a", previous: updated, mode: .delta)
    precondition(same.snapshot!.cropRatio == 0 && same.lines[0].contains("unchanged"))
    let other = performWindowOCRDetailed(app: target, capture: image, baselineKey: "b", previous: updated)
    precondition(other.snapshot!.cropRatio == 1)
    submit(pixels(text: ""))
    let removed = performWindowOCRDetailed(app: target, capture: latest(), baselineKey: "a", previous: updated)
    precondition(removed.snapshot!.records.count == 2 && removed.lines.last!.hasPrefix("- @ocr"))
    submit(pixels(text: "Ready"))
    let added = performWindowOCRDetailed(app: target, capture: latest(), baselineKey: "a", previous: removed.snapshot)
    precondition(added.snapshot!.records.count == 3 && added.lines.last!.hasPrefix("+ @ocr"))
    let next = latest()
    let changedFrame = SnapshotToken(windowId: 41, frame: screen.offsetBy(dx: 1, dy: 0), generation: 3)
    let changedID = SnapshotToken(windowId: 42, frame: screen, generation: 3)
    for token in [changedFrame, changedID] {
        let moved = WindowCapture(history: next.history, image: next.image, token: token)
        precondition(ocrRegion(moved, previous: added.snapshot!) == nil)
    }
    var largeEdit = next
    largeEdit.history!.advance(CGRect(x: 0, y: 0, width: screen.width, height: screen.height * 0.4))
    precondition(ocrRegion(largeEdit, previous: added.snapshot!) == nil)
    let clipped = next.cropped(to: WindowClip(x: 60, y: 150, w: 210, h: 120))!
    precondition(ocrRegion(clipped, previous: added.snapshot!) == nil)
case "wait":
    submit(pixels())
    let clip = CGRect(x: 140, y: 90, width: 40, height: 40)
    DispatchQueue.global().asyncAfter(deadline: .now() + 0.04) {
        submit(pixels([otherEdit]))
        submit(pixels([otherEdit, smallEdit]))
    }
    let result = frames.wait(clip: clip, minChangedPx: 64, quietMs: nil, until: visualClock() + 2)
    precondition(result.hasPrefix("# visual_change seq=3 rect=150,102,5,6"), result)
    DispatchQueue.global().asyncAfter(deadline: .now() + 0.02) { submit(pixels([otherEdit])) }
    let timeout = frames.wait(clip: clip, minChangedPx: 120, quietMs: nil, until: visualClock() + 0.15)
    precondition(timeout.contains("timed out"))
case "handoff":
    let baseline = pixels()
    let edit = pixels([smallEdit])
    var polls = 0
    let result = frames.wait(clip: nil, minChangedPx: 64, quietMs: nil, until: visualClock() + 1) {
        polls += 1
        frames.receive(baseline, at: visualClock(), fromStream: false)
        submit(edit)
        frames.receive(baseline, at: visualClock(), fromStream: false)
    }
    precondition(polls == 1 && result.hasPrefix("# visual_change seq=2"), result)
    let published = latest()
    submit(edit)
    precondition(latest().image === published.image && latest().history!.stamp.seq == 2)
    frames.interrupted()
    precondition(frames.latestFrame(generation: 3, windowID: 41, maxAgeMs: 250) == nil)
    let recovered = frames.wait(clip: nil, minChangedPx: 64, quietMs: nil, until: visualClock() + 1) {
        frames.receive(baseline, at: visualClock(), fromStream: false)
    }
    precondition(recovered.hasPrefix("# visual_change seq=3"), recovered)
case "screenshots":
    submit(pixels())
    let first = latest()
    var ocr = OCRSnapshot(token: first.token, records: [])
    ocr.pixelDigest = first.pixels(nodes: [], title: "")
    let fresh = WindowCapture(image: first.image, token: first.token)
    precondition(fresh.revalidated(ocr, generation: 7)?.token.generation == 7)
    precondition(first.revalidated(ocr, generation: 7) == nil)
    submit(pixels([smallEdit]))
    let changed = WindowCapture(image: latest().image, token: first.token)
    precondition(changed.revalidated(ocr, generation: 7) == nil)
    for token in [SnapshotToken(windowId: 42, frame: screen, generation: 7),
                  SnapshotToken(windowId: 41, frame: screen.offsetBy(dx: 1, dy: 0), generation: 7)] {
        precondition(WindowCapture(image: first.image, token: token).revalidated(ocr, generation: 7) == nil)
    }
    let title = NodeRecord(uid: "@a1", structKey: "title", role: "statictext", label: "Canvas",
                           value: "", enabled: true, x: -700, y: 51, w: 60, h: 20)
    ocr.pixelDigest = first.pixels(nodes: [title], title: "Canvas")
    submit(pixels([CGRect(x: 20, y: 16, width: 52, height: 16)]))
    let repaint = WindowCapture(image: latest().image, token: first.token)
    let verified = repaint.revalidated(ocr, generation: 7)!
    precondition(verified.pixelDigest!.content == ocr.pixelDigest!.content)
    precondition(verified.pixelDigest!.title != ocr.pixelDigest!.title)
    precondition(changed.revalidated(ocr, generation: 7) == nil)
case "stop":
    submit(pixels())
    let start = visualClock()
    DispatchQueue.global().asyncAfter(deadline: .now() + 0.03) {
        FileManager.default.createFile(atPath: ProcessInfo.processInfo.environment["FMU_STOP_FILE"]!, contents: Data())
    }
    let message = frames.wait(clip: nil, minChangedPx: 1, quietMs: nil, until: start + 1)
    precondition(message == userStoppedErrorMessage && visualClock() - start < 0.5)
case "quiet":
    precondition(frames.wait(clip: nil, minChangedPx: 1, quietMs: 5, until: visualClock() + 0.02).contains("timed out"))
    let edited = pixels([smallEdit])
    submit(pixels())
    let ready = DispatchSemaphore(value: 0)
    let go = DispatchSemaphore(value: 0)
    let editDone = DispatchSemaphore(value: 0)
    var editAt = 0.0
    Thread.detachNewThread {
        ready.signal()
        go.wait()
        Thread.sleep(forTimeInterval: 0.05)
        editAt = visualClock()
        submit(edited)
        editDone.signal()
    }
    ready.wait()
    let start = visualClock()
    go.signal()
    let result = frames.wait(clip: nil, minChangedPx: 1, quietMs: 500, until: start + 5)
    let finished = visualClock()
    editDone.wait()
    precondition(
        result == "# visual_quiet seq=2" && finished - start >= 0.54 && finished - editAt >= 0.49,
        "\(result) dt=\(finished - start) sinceEdit=\(finished - editAt)"
    )
    frames.stop()
    precondition(frames.wait(clip: nil, minChangedPx: 1, quietMs: 0, until: start + 6).contains("unavailable"))
case "denied":
    let unavailable = captureAppWindowCGImage(app: target, generation: 1)
    precondition(unavailable == nil)
    let node = NodeRecord(uid: "@a1", structKey: "1", role: "text", label: "Label",
                          value: "", enabled: true, x: 1, y: 1, w: 20, h: 10)
    let fallback = performWindowOCRDetailed(app: target, capture: unavailable, fallbackNodes: [node])
    precondition(fallback.snapshot == nil && fallback.lines.first!.contains("Screen Recording denied"))
    precondition(fallback.lines.last!.hasPrefix("@ax-text"))
case "decode":
    let json = #"{"ocrMode":"full","steps":[{"op":"waitForVisualChange","timeoutMs":123,"minChangedPx":40},{"op":"waitForVisualQuiet","quietMs":80},{"op":"ocr","ocrMode":"delta"}]}"#
    let req = try JSONDecoder().decode(BatchRequest.self, from: Data(json.utf8))
    let steps = try JSONDecoder().decode([StepSpec].self, from: JSONEncoder().encode(req.steps!))
    precondition(steps[0].effectiveOp == "waitForVisualChange" && steps[0].timeoutMs == 123 && steps[0].minChangedPx == 40)
    precondition(steps[1].effectiveOp == "waitForVisualQuiet" && steps[1].quietMs == 80)
    precondition(req.ocrMode == .full && steps[2].ocrMode == .delta)
default: fatalError("unknown scenario")
}
