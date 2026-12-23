// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

// Exercise the production main-thread drawing and status paths without AX permission.
NSApplication.shared.setActivationPolicy(.accessory)
MenuBarController.shared.setup(socketPath: "fixture.sock")
let group = DispatchGroup()
for worker in 0..<8 {
    DispatchQueue.global().async(group: group) {
        let owner = "guide-\(worker)"
        func request(_ fields: [String: Any]) -> BatchRequest {
            let data = try! JSONSerialization.data(withJSONObject: fields.merging(["agent": owner]) { a, _ in a })
            return try! JSONDecoder().decode(BatchRequest.self, from: data)
        }
        let spec = request(["annotate": [["kind": "card", "step": worker + 1, "text": "Check the value",
                                         "target": ["x": 120, "y": 160]]]]).annotate![0]
        let mark = AnnotationMark(id: "item", owner: owner, app: "fixture", pid: getpid(), windowID: 42,
                                  spec: spec, preview: false, includeInCapture: false, expires: .infinity,
                                  frame: CGRect(x: 0, y: 0, width: 400, height: 400),
                                  box: CGRect(x: 120, y: 160 + 30 * worker, width: 100, height: 20))
        for _ in 0..<12 {
            let status = request(["statusUpdate": ["state": "working", "surface": "web", "op": "click"]])
            precondition(executeRequest(status).hasPrefix("# fmu-menubar"))
            onAnnotationMain {
                let controller = FMUAnnotationController.shared
                controller.show([mark], owner: owner, window: 42, preview: false)
                precondition(controller.panels.contains { $0.isVisible && $0.ignoresMouseEvents })
            }
            precondition(executeRequest(request(["statusBar": true])).hasPrefix("# fmu-menubar"))
            precondition(executeRequest(request(["clearAnnotations": true])).hasPrefix("# annotations cleared="))
            precondition(executeRequest(request(["statusUpdate": ["state": "done"]])).hasPrefix("# fmu-menubar"))
        }
    }
}
group.notify(queue: .main) {
    precondition(FMUAnnotationController.shared.marks.isEmpty)
    precondition(FMUAnnotationController.shared.timer == nil)
    exit(0)
}
NSApplication.shared.run()
