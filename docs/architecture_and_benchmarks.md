# Faster Mac Use (`fmu`) — Architecture Constraints & Benchmarks

Full per-system matrices: [`benchmarks/results/latest_benchmark.md`](../benchmarks/results/latest_benchmark.md) and [`latest_benchmark.json`](../benchmarks/results/latest_benchmark.json).

## 1. Non-Discoverable Platform Boundaries

1. **Single-daemon `ws://127.0.0.1:19222/ext` & Chrome 136+/144+ modals:** Direct remote-debugging connects trigger focus-stealing `"Allow remote debugging?"` prompts. `extension/background.js` connects outward to `/tmp/fmu-runtime.sock` (`serve_mcp()` proxies via `execute_via_daemon`). `mode: "extension"`/`"live"` fails fast when disconnected; default `mode: "chrome"` emits `bridge="headless-fallback"` + `! warning:`.
2. **Web rich-text editors & clipboard safety:** Chrome `contenteditable` (Draft.js/ProseMirror) caches stale `kAXValueAttribute`, and `Select All`+`Paste` clobbers non-string `NSPasteboard.general` (e.g. screenshots). Drive web editors via Browser DOM (`surface: "web"` / CDP `Input.insertText`); `fmu-ax` `op: "set"` never touches `NSPasteboard.general` and verifies read-back.
3. **Multi-window `CGEvent.postToPid`:** macOS routes `CGEvent.postToPid` to `AXMainWindow` even for background `AXUIElement` targets (`AXMain = false`). `fmu-ax` rejects raw key events on non-main windows with `! errors:`.
4. **`NSOpenPanel` TCC lock vs CDP upload:** Synthetic AX cannot click the disabled `Open` button in `openAndSavePanelService`. Browser uploads bypass it via CDP `DOM.setFileInputFiles` (`tab.upload(...)`); `fmu-ax` reports an actionable error if it hits a disabled `Open` button.
5. **Table folding & observation masking:** Folding `<tbody>` rows past row 6 while indexing all controls cut Workload A initial obs from 1,520 to 810 tok; 18-token tombstones for superseded snapshots prevent O(N²) context growth.
6. **OpenCLI CDP relay & W3C WebMCP (`src/fmu/cdp_relay.py`, `src/fmu/browser_runtime_js.py`):** `fmu opencli` / `cua.opencli()` exposes an ephemeral loopback `OPENCLI_CDP_ENDPOINT` over `:19222/ext` using opt-in `cdpSubscribe`/`cdpEvent` (0 tabs for public commands; auto-closed background `"Agent"` tab for auth SPAs). In-page runtime supports W3C WebMCP (`document.modelContext ?? navigator.modelContext`, `navigator.modelContextTesting`, `<form toolname>`, `window.__fmu.listWebMcpTools()`).

## 2. 5-Workload Summary (`o200k_base`)

`fmu` (`live`, 268 schema tok, 0px/0-focus BG-safe, Agent TabGroup, Mac AX, Multi-Cursor) vs baselines:

| Workload | `fmu` (`live`) | Closest Baseline | Stacked / Pixel |
| :--- | :--- | :--- | :--- |
| **Workload A** (SaaS, 10 ops, 140+ controls) | 2–3 turns, 1,290 (WebMCP) / 2,024 cum tok, 94–133 ms | Codex CUA: 3t, 5,732 tok, 359 ms | `@playwright/mcp`: 10t, 231,125 tok, 1,850 ms |
| **Workload B** (macOS `Calculator`, 11 ops) | 2 turns, 1,264 cum tok, 395 ms | Codex CUA: 2t, 1,502 tok, 554 ms | `ocu` v0.2.1: 11t, 48,477 tok, 12,718 ms |
| **Workload C** (Hybrid Chrome + Native, 14 ops) | 3 turns, 2,179 cum tok, 335 ms | Codex CUA: 3t, 2,437 tok, 568 ms | Stacked MCPs: 14t, 129,010 tok, 3,200 ms |
| **Workload D** (3-Cursor Swarm, 25 ops) | 2 turns, 1,510 cum tok, 326 ms | Codex CUA (serial): 6t, 15,923 tok, 1,122 ms | Pixel CUA (collides): 25t, 430,800 tok, 7,600 ms |
| **Workload E** (30-Op Triage + Native OCR) | 5 turns, 4,584 cum tok, 494 ms | Codex CUA + shots: 5t, 8,355 tok, 942 ms | Pixel CUA: 30t, 620,535 tok, 9,200 ms |

## 3. CAPTCHA Detection & Solving

- **Fixtures:** [`benchmarks/run_captcha_benchmark.py`](../benchmarks/run_captcha_benchmark.py) and [`latest_captcha_benchmark.md`](../benchmarks/results/latest_captcha_benchmark.md) (28/28, 0 FP/FN, 25.7 ms warm status, 70 status tok, 426 ms auto-resume).
- **Loop:** Real Chrome fingerprint/cookies/IP + compact detection + autonomous in-page CDP click/vision solve inside `waitFor`/Submit -> opt-in solver API (CapSolver/2Captcha/Anti-Captcha/CapMonster) after 8 s grace -> non-interfering human handoff. Stealth browsers are inconsistent and token solvers need proxy consistency, so solvers stay opt-in.
- **Live evals:** Use self-owned testbeds with server-side token checks and identical target/IP/retry/pass criteria; never benchmark third-party production sites.
