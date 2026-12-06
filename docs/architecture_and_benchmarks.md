# Faster Mac Use (`fmu`) — Architecture Constraints & 5-Workload Benchmarks

Raw benchmark outputs live in [`benchmarks/results/latest_benchmark.json`](https://github.com/lifan-builds/faster-mac-use/blob/main/benchmarks/results/latest_benchmark.json) and [`benchmarks/results/latest_benchmark.md`](https://github.com/lifan-builds/faster-mac-use/blob/main/benchmarks/results/latest_benchmark.md).

## 1. Platform Constraints & Non-Discoverable Design Boundaries

1. **Single-daemon ownership of `ws://127.0.0.1:19222/ext` & Chrome 136+/144+ consent modal avoidance:** Direct WebSocket connections to Chrome's default remote-debugging port file trigger Chrome 136+/144+ focus-stealing `"Allow remote debugging?"` modals on every connect. Instead, `extension/background.js` connects outward to the single `/tmp/fmu-runtime.sock` daemon (`serve_mcp()` proxies `tools/call` via `execute_via_daemon` so `fmu mcp` never contends on port `19222`). `mode: "extension"` / `"live"` fails fast when disconnected; default `mode: "chrome"` on external URLs emits `bridge="headless-fallback"` + `! warning:` rather than failing silently.
2. **Web rich-text editors (`contenteditable` / Draft.js / ProseMirror) & clipboard safety:** Chrome `contenteditable` editors expose per-block `statictext` children while caching stale `kAXValueAttribute`, and `Select All` + `Paste` clobbers non-string `NSPasteboard.general` contents (e.g. screenshots). Drive web editors through the Browser DOM tier (`surface: "web"` / CDP `Input.insertText`); in `fmu-ax`, `op: "set"` never writes `NSPasteboard.general` and verifies read-back.
3. **Multi-window `CGEvent.postToPid` routing:** macOS delivers `CGEvent.postToPid(pid)` keystrokes to `AXMainWindow` even when `AXUIElement` targets a background window (`AXMain = false`). `fmu-ax` blocks raw key events on non-main background windows with an explicit `! errors:` diagnostic instead of leaking keystrokes into the user's active window.
4. **Native `NSOpenPanel` TCC lock vs CDP file uploads:** Synthetic macOS AX cannot click the disabled `Open` button inside `openAndSavePanelService` sheets under macOS TCC. Browser uploads bypass `NSOpenPanel` via CDP `DOM.setFileInputFiles` (`tab.upload(...)`), and `fmu-ax` surfaces an actionable error if it encounters a disabled `NSOpenPanel` `Open` button.
5. **Pre-registered table folding & observation masking:** Folding unqueried `<tbody>` rows beyond row 6 while indexing all controls cut Workload A initial observations from **1,520 → 810 tokens** without requiring unfolds; replacing superseded snapshots with 18-token tombstones prevents O(N²) context growth on 30-step runs.
6. **Zero-extension CDP relay for OpenCLI & 2026 W3C WebMCP (`src/fmu/cdp_relay.py`, `src/fmu/browser_runtime_js.py`):** `fmu opencli` / `cua.opencli()` spawns an ephemeral loopback CDP WebSocket (`OPENCLI_CDP_ENDPOINT=ws://127.0.0.1:<port>/cdp`) backed by FMU's existing `:19222/ext` MV3 bridge using opt-in `cdpSubscribe` / `cdpUnsubscribe` + `cdpEvent` forwarding (zero overhead on regular tabs). Public commands open `0` tabs; authenticated/signed-SPA commands lazily allocate one ephemeral background `"Agent"` tab and auto-close it on teardown—unlocking 1,291 commands across 171+ `jackwener/OpenCLI` adapters without a second Chrome extension or OpenCLI daemon. The in-page runtime also supports 2026 W3C WebMCP (`document.modelContext ?? navigator.modelContext`, `navigator.modelContextTesting`, declarative `<form toolname>`, and `window.__fmu.listWebMcpTools()`).

---

## 2. Comprehensive 5-Workload Benchmark Results (`o200k_base`)

### Workload A — Enterprise SaaS Console (10 UI Operations, 140+ Interactive Controls, Top-of-DOM Banner Insertion)

| System | Mode | Schema Tok | Turns | Raw Obs Tok | Peak Context Tok | Cumulative Input Tok | Engine (ms) | Est E2E (s) | BG Safe (0px/0-focus) | Agent TabGroup | Mac AX | Multi-Cursor |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: |
| **`faster-mac-use` + WebMCP (`navigator.modelContext`)** | `live` | **268** | **2** | **658** | **1,103** | **1,290** | **94** | **2.78s** | **YES** | **YES** | **YES** | **YES** |
| **`faster-mac-use` + Virtual WebMCP Macro (`~/.fmu/macros/`)** | `live` | **268** | **2** | **671** | **1,108** | **1,290** | **97** | **2.67s** | **YES** | **YES** | **YES** | **YES** |
| **`faster-mac-use` (Ours: Warm Daemon + REPL + Diff + Mask)** | `live` | **268** | 3 | 810 | **1,103** | **2,024** | 133 | 4.06s | **YES** | **YES** | **YES** | **YES** |
| **`faster-mac-use` (Unmasked History)** | `live` | 268 | 3 | 810 | 1,538 | 3,069 | 133 | 4.06s | YES | YES | YES | YES |
| **OpenAI Codex CUA (`cua_repl` Reference)** | `protocol-exact` | 285 | 3 | 2,477 | 3,222 | 5,732 | 359 | 4.28s | YES | YES | YES | NO |
| **`OpenBrowser MCP` (`openbrowser-ai` CodeAgent)** | `protocol-exact` | 520 | 3 | 3,449 | 4,427 | 7,855 | 640 | 4.54s | YES | NO | NO | NO |
| **`agy-cua` (Legacy v0 Baseline)** | `live` | 334 | 3 | 4,489 | 5,403 | 10,132 | 2,120 | 7.55s | YES | NO | YES | NO |
| **`Reflex MCP` (Batched Scoped Reader)** | `protocol-exact` | 890 | 4 | 2,693 | 4,047 | 11,409 | 820 | 5.65s | YES | NO | NO | NO |
| **`Browserbase Stagehand v4` (Cold Run)** | `protocol-exact` | 650 | 4 | 12,245 | 4,972 | 18,106 | 1,350 | 11.81s | YES | NO | NO | NO |
| **`vercel-labs/agent-browser` (v0.41.2)** | `live` | 380 | 4 | 12,685 | 13,572 | 23,288 | 1,763 | 7.13s | YES | NO | NO | NO |
| **`Microsoft @playwright/cli`** | `protocol-exact` | 420 | 5 | 8,153 | 8,958 | 28,356 | 1,450 | 6.14s | YES | NO | NO | NO |
| **`playwriter` (v0.4.0 MCP)** | `protocol-exact` | 12,592 | 3 | 8,161 | 21,244 | 51,169 | 910 | 5.22s | YES | NO | NO | NO |
| **`Anthropic Claude in Chrome` (Extension MCP)** | `protocol-exact` | 2,650 | 9 | 7,565 | 10,628 | 55,108 | 2,100 | 10.54s | YES | YES | NO | NO |
| **`Anthropic Pixel CUA` (`computer` Vision Loop)** | `protocol-exact` | 310 | 11 | 15,059 | 15,851 | 83,215 | 3,400 | 14.40s | NO | NO | YES | NO |
| **`Google chrome-devtools-mcp` (`--autoConnect`)** | `protocol-exact` | 4,150 | 8 | 32,952 | 37,524 | 143,352 | 1,620 | 9.32s | NO | NO | NO | NO |
| **`Microsoft @playwright/mcp` (v0.0.84)** | `protocol-exact` | 4,380 | 10 | 40,720 | 45,580 | 231,125 | 1,850 | 11.97s | NO | NO | NO | NO |

### Workload B — Native macOS Background App Control (`Calculator`, 11 UI Operations)

| System | Mode | Schema Tok | Turns | Raw Obs Tok | Peak Context Tok | Cumulative Input Tok | Engine (ms) | Est E2E (s) | BG Safe (0px/0-focus) | Agent TabGroup | Mac AX | Multi-Cursor |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: |
| **`faster-mac-use` (Ours: Swift Daemon + `AXObserver` + UID Diff)** | `live` | **268** | **2** | **267** | **826** | **1,264** | **395** | **3.06s** | **YES** | **YES** | **YES** | **YES** |
| **OpenAI Codex CUA (`cua_repl` Reference)** | `protocol-exact` | 285 | 2 | 420 | 1,132 | 1,502 | 554 | 3.22s | YES | YES | YES | NO |
| **`agy-cua` (Legacy v0 Baseline)** | `protocol-exact` | 334 | 2 | 1,602 | 2,434 | 2,941 | 744 | 4.29s | YES | NO | YES | NO |
| **`steipete/Peekaboo` (`AXorcist` Swift MCP)** | `protocol-exact` | 1,120 | 5 | 1,025 | 2,565 | 9,540 | 980 | 6.11s | YES | NO | YES | NO |
| **`trycua/cua` (`cua-driver` Background AX MCP)** | `protocol-exact` | 980 | 6 | 609 | 2,011 | 9,779 | 1,180 | 7.18s | YES | NO | YES | NO |
| **`open-computer-use` (`ocu` v0.2.1 MCP)** | `live` | 1,507 | 11 | 5,467 | 7,467 | 48,477 | 12,718 | 23.86s | YES | NO | YES | NO |

### Workload C — Cross-Surface Hybrid Workflow (14 UI Operations Across Multi-Tab `"Agent"` Browser + Native macOS)

| System | Mode | Schema Tok | Turns | Raw Obs Tok | Peak Context Tok | Cumulative Input Tok | Engine (ms) | Est E2E (s) | BG Safe (0px/0-focus) | Agent TabGroup | Mac AX | Multi-Cursor |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: |
| **`faster-mac-use` (Ours: Full Architecture)** | `live` | **268** | **3** | **236** | **1,083** | **2,179** | **335** | **5.75s** | **YES** | **YES** | **YES** | **YES** |
| **OpenAI Codex CUA (`cua_repl` Reference)** | `protocol-exact` | 285 | 3 | 783 | 1,647 | 2,437 | 568 | 5.98s | YES | YES | YES | NO |
| **Stacked MCPs (`@playwright/mcp` + `open-computer-use`)** | `protocol-exact` | 5,888 | 14 | 6,314 | 12,650 | 129,010 | 3,200 | 16.32s | NO | NO | YES | NO |

### Workload D — Multi-Cursor Parallel Swarm (3 Concurrent Agents, 25 UI Operations Across 2 Chrome Tab Groups + Native macOS Calculator)

| System | Mode | Schema Tok | Turns | Raw Obs Tok | Peak Context Tok | Cumulative Input Tok | Engine (ms) | Est E2E (s) | BG Safe (0px/0-focus) | Agent TabGroup | Mac AX | Multi-Cursor |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: |
| **`faster-mac-use` (Ours: 3-Cursor Parallel Swarm + Diff + Mask)** | `live` | **268** | **2** | **925** | **1,547** | **1,510** | **326** | **7.00s** | **YES** | **YES** | **YES** | **YES** |
| **OpenAI Codex CUA (3 Agents Serialized Single-Session)** | `protocol-exact` | 285 | 6 | 3,343 | 5,172 | 15,923 | 1,122 | 21.15s | YES | YES | YES | NO |
| **`browser-use v2` (Asyncio Multi-Agent CDP — Web Only)** | `protocol-exact` | 740 | 6 | 5,346 | 7,024 | 21,429 | 1,540 | 13.99s | YES | NO | NO | YES |
| **`trycua/cua` + `OpenBrowser MCP` (Multi-Agent Stack)** | `protocol-exact` | 1,500 | 9 | 6,857 | 9,586 | 47,678 | 1,780 | 20.42s | YES | NO | YES | YES |
| **Stacked MCPs (`@playwright/mcp --isolated` + `open-computer-use`)** | `protocol-exact` | 5,888 | 25 | 11,275 | 17,738 | 293,950 | 4,850 | 28.91s | NO | NO | YES | NO |
| **`Anthropic Pixel CUA` (Single Physical Cursor — Collides)** | `protocol-exact` | 310 | 25 | 34,225 | 35,185 | 430,800 | 7,600 | 32.60s | NO | NO | YES | NO |

### Workload E — Long-Horizon 30-Op Multi-Order Triage + Zero-Vision Window OCR (`OSWorld 2.0` / `MacArena` Regime)

| System | Mode | Schema Tok | Turns | Raw Obs Tok | Peak Context Tok | Cumulative Input Tok | Engine (ms) | Est E2E (s) | BG Safe (0px/0-focus) | Agent TabGroup | Mac AX | Multi-Cursor |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: |
| **`faster-mac-use` (Ours: 5-Turn REPL + Diff + Mask + Native OCR)** | `live` | **268** | **5** | **991** | **1,597** | **4,584** | **494** | **8.97s** | **YES** | **YES** | **YES** | **YES** |
| **`faster-mac-use` (Unmasked History)** | `live` | 268 | 5 | 991 | 1,947 | 5,618 | 494 | 8.97s | YES | YES | YES | YES |
| **OpenAI Codex CUA (`cua_repl` + Screenshot Fallback)** | `protocol-exact` | 285 | 5 | 2,956 | 3,929 | 8,355 | 942 | 9.42s | YES | YES | YES | NO |
| **Stacked MCPs (`@playwright/mcp` + `open-computer-use`)** | `protocol-exact` | 5,888 | 30 | 14,430 | 20,968 | 400,725 | 6,100 | 35.35s | NO | NO | YES | NO |
| **`Anthropic Pixel CUA` (30-Step Screenshot Loop)** | `protocol-exact` | 310 | 30 | 41,070 | 42,090 | 620,535 | 9,200 | 39.20s | NO | NO | YES | NO |

---

## CAPTCHA Detection & Handoff Benchmark

Controlled fixtures live in [`benchmarks/run_captcha_benchmark.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/benchmarks/run_captcha_benchmark.py); latest output: [`benchmarks/results/latest_captcha_benchmark.md`](https://github.com/lifan-builds/faster-mac-use/blob/main/benchmarks/results/latest_captcha_benchmark.md). The corpus covers rendered widgets, solved response fields, interstitials, invisible/nonblocking reCAPTCHA, unrendered placeholders, prose mentions, ordinary iframes, and a large-DOM negative. It measures accuracy, warm status latency, structured/full output tokens, headless fast-fail latency, and explicit/automatic resume latency. Current synthetic baseline: **28/28 correct**, **0 FP / 0 FN**, **25.7 ms** median warm status latency, **70** median status tokens (**80** positive / **50** negative), **108** median full-output tokens (**122** positive / **91.5** negative), and **426 ms** scripted auto-resume.

```bash
python3 benchmarks/run_captcha_benchmark.py --repeat 3 --strict \
  --json-out benchmarks/results/latest_captcha_benchmark.json \
  --md-out benchmarks/results/latest_captcha_benchmark.md
```

**v0.7.0 autonomous in-page solving.** `waitFor` in visible Chrome soft-solves reCAPTCHA/hCaptcha/Turnstile via trusted CDP clicks (verified in real Chrome), escalates to a configured solver service (CapSolver/2Captcha/Anti-Captcha/CapMonster — sitekey extraction, token injection + callbacks) after an 8 s grace, then falls back to human handoff — browser-use's detect → solve-in-page → human-fallback loop in the user's real session.

**Competitive research lessons.** Browser Use, Browserbase, Browserless, Steel, and Hyperbrowser converge on one control loop: detect precisely, stop driving the page, solve in-page, verify post-solve state, human takeover only after a bounded wait. Cloud tools cut challenge incidence with fingerprints/residential proxies; open-source stealth browsers (Patchright, nodriver, Camoufox) are inconsistent against real bot management. Token-solving services need sitekeys/injection and proxy consistency, so FMU keeps them strictly opt-in: the default local path is real Chrome fingerprint/cookies/IP + compact detection + autonomous soft-solve + non-interfering handoff.

For authorized live evaluation, use a self-owned testbed with identical forms behind reCAPTCHA checkbox/invisible, hCaptcha easy/hard, Turnstile invisible/managed, Friendly Captcha, GeeTest, and a no-CAPTCHA control. Repeat each configuration at least 20 times, verify tokens server-side, and record detection precision/recall, time-to-detect/handoff/resume, human solve time, agent turns, status/observation tokens, recurrence after resume, and false handoffs. Do not benchmark third-party production sites or compare vendor pass rates unless target selection, IP policy, pass criteria, and retry counts are identical.
