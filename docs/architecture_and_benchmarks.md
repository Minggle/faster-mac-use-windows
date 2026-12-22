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

The December 13, 2026 run counted 1,315 tokens for the FMU MCP schema. Across all five live FMU workloads, the guard recorded 0.0 px of cursor movement and zero focus changes. The Codex column models the reference protocol. Times exclude model inference.

| Workload | FMU live · cumulative tokens / engine time | Codex CUA reference |
| --- | --- | --- |
| **Workload A** (web console, 10 operations) | 3,382 / 104 ms WebMCP or 5,161 / 281 ms DOM diff | 7,390 / 559 ms |
| **Workload B** (Calculator, 11 operations) | 3,358 / 359 ms | 1,502 / 509 ms |
| **Workload C** (web and native, 14 operations) | 5,422 / 424 ms | 2,736 / 683 ms |
| **Workload D** (three agents, 25 operations) | 3,590 / 626 ms | 20,192 / 1,842 ms |
| **Workload E** (triage and OCR, 30 operations) | 9,708 / 841 ms | 8,910 / 1,420 ms |

## 3. CAPTCHA Detection & Solving

- **Fixtures:** [`benchmarks/run_captcha_benchmark.py`](../benchmarks/run_captcha_benchmark.py) and [`latest_captcha_benchmark.md`](../benchmarks/results/latest_captcha_benchmark.md) (28/28, 0 FP/FN, 25.7 ms warm status, 70 status tok, 426 ms auto-resume).
- **Loop:** Real Chrome fingerprint/cookies/IP + compact detection + autonomous in-page CDP click/vision solve inside `waitFor`/Submit -> opt-in solver API (CapSolver/2Captcha/Anti-Captcha/CapMonster) after 8 s grace -> non-interfering human handoff. Stealth browsers are inconsistent and token solvers need proxy consistency, so solvers stay opt-in.
- **Live evals:** Use self-owned testbeds with server-side token checks and identical target/IP/retry/pass criteria; never benchmark third-party production sites.
