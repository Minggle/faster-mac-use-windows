# Faster Mac Use (`fmu`)

[中文说明 (README_ZH.md)](README_ZH.md)

> **Windows port preview:** this contribution branch adds a native Windows backend alongside macOS, including opt-in Live View and tray controls. Install from this checkout using the instructions below; the PyPI commands in the upstream quickstart do not install this branch. The December 2 Windows follow-up passed 160 isolated CI tests; the installed Antigravity MCP also passed real Chrome verification with zero cursor movement and focus changes. Earlier macOS acceptance passed 74 tests. See the [validation report](docs/windows-validation.md) for exact versions and remaining hardware checks.

[![PyPI](https://img.shields.io/pypi/v/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![Downloads](https://img.shields.io/pypi/dm/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![GitHub stars](https://img.shields.io/github/stars/lifan-builds/faster-mac-use?style=flat)](https://github.com/lifan-builds/faster-mac-use/stargazers) [![Glama Score](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use/badges/score.svg)](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use) ![Python](https://img.shields.io/badge/python-3.10%2B-blue) ![macOS](https://img.shields.io/badge/platform-macOS-lightgrey)

`fmu` lets AI agents drive your logged-in Chrome tabs and native macOS apps in the background — now bundled with the **[`browser-routing` skill](.agents/skills/browser-routing/SKILL.md)** and a **one-command Antigravity plugin**. Your mouse stays where you left it (`0.0 px` drift), your active window keeps focus, Chrome 144 shows zero remote-debugging popups, and each step returns a few hundred tokens of `+`/`~`/`-` `@uid` text diffs instead of a screenshot.

> **Highly recommended for Antigravity users:** Antigravity's built-in computer-use / browser subagent runs inside a slow, isolated webview that cannot share your logged-in Chrome sessions. Installing the `faster-mac-use` + `browser-routing` bundle wires the MCP engine, the 5-lane routing skill, and an always-on routing rule as a single native Antigravity plugin — turning real-world browser and macOS interaction into sub-150 ms background calls.

![Faster Mac Use + Browser Routing 5-Lane Agent Harness](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/browser-routing-bundle.png)

## Quickstart (Engine + `browser-routing` Skill Bundle)

### 1. Antigravity (Recommended — 1-command native plugin)

Installs the complete Antigravity plugin to `~/.gemini/config/plugins/faster-mac-use/` (`faster-mac-use` MCP + `browser-routing` skill + always-on routing rule; loads live on the next turn without touching `config.json`):

```bash
uvx --from faster-mac-use fmu setup --antigravity

# Or install the full 'Agent Hands + Vault' bundle (faster-mac-use + Agent Autofill):
uvx --from faster-mac-use fmu setup --antigravity --with-autofill
```

### 2. Claude Code, Codex, or Cursor

Install the bundled `browser-routing` skill (add `--with-autofill` to wire [`agent-autofill`](https://github.com/lifan-builds/agent-autofill) MCP + `agent-autofill` skill) and register the MCP server:

```bash
# Install skill into ~/.agents/skills + detected harnesses (--claude, --codex, --cursor, --all, --with-autofill)
uvx --from faster-mac-use fmu setup --all --with-autofill

# Register MCP server
claude mcp add faster-mac-use -- uvx --from faster-mac-use fmu mcp
codex mcp add faster-mac-use -- uvx --from faster-mac-use fmu mcp
```

Or drop it into any MCP client config (and copy [`.agents/skills/browser-routing/SKILL.md`](.agents/skills/browser-routing/SKILL.md) into your skills folder):

```json
{
  "mcpServers": {
    "faster-mac-use": { "command": "uvx", "args": ["--from", "faster-mac-use", "fmu", "mcp"] }
  }
}
```

### 3. DeepSeek Harness (dsh) desktop users

Install the bundled `browser-routing` skill (`~/.agents/skills`) and register `faster-mac-use` in `~/.dsh/profiles/desktop/cordis.patch.yml` (hot-reloaded on save, no restart; new sessions get the `mcp__faster-mac-use__cua` tool):

```bash
uvx --from faster-mac-use fmu setup --dsh
```

Or configure manually (`fmu setup --skill-only` plus one entry in `~/.dsh/profiles/desktop/cordis.patch.yml`, replacing any standalone `[]` placeholder):

```yaml
- insert:
    - id: mcp-faster-mac-use
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: "faster-mac-use"
        transport: "stdio"
        command: "uvx"
        args: [ "--from", "faster-mac-use", "fmu", "mcp" ]
        startupTimeoutMs: 120000
```

To drive logged-in Chrome background tab groups, also load the bundled unpacked MV3 extension once (see [Load the bundled Chrome MV3 extension](#load-the-bundled-chrome-mv3-extension-for-logged-in-chrome-tabs) below).

### 4. Try it right now in 5 seconds (zero install, zero focus change)

Run `7 × 6 =` in macOS Calculator in the background with [`uv`](https://docs.astral.sh/uv/):

```bash
uvx --from faster-mac-use fmu '{
  "surface": "app",
  "app": "Calculator",
  "steps": [
    {"op": "key", "name": "escape"},
    {"op": "click", "name": "7"},
    {"op": "click", "name": "Multiply"},
    {"op": "click", "name": "6"},
    {"op": "click", "name": "Equals"}
  ]
}'
```

Installing from `uvx` or PyPI? [Star `lifan-builds/faster-mac-use` on GitHub](https://github.com/lifan-builds/faster-mac-use) to follow releases and help other Mac & Antigravity builders find it.

## Why Bundle `faster-mac-use` + `browser-routing`?

Shipping a fast MCP engine alone is only half the harness. Without a routing skill, agents still fall back to slow built-in browser subagents, launch a full browser just to read a YouTube transcript or search Google, insert blind `wait(3000)` sleeps, re-read full DOM dumps instead of `.diff()`, and leave orphan tabs behind.

Pairing **`faster-mac-use`** (the engine) with **[`browser-routing`](.agents/skills/browser-routing/SKILL.md)** (the routing contract) fixes both sides:

| Task | Route chosen by `browser-routing` | Typical speed / footprint |
| --- | --- | --- |
| **APIs, Git, structured data** | Native CLI / API / MCP connector (`gh`, `curl`, local MCPs) | `0` browser tokens |
| **Repeated / headlessified sites** | `fmu site` / `cua.fetch()` (auto-learned T1 `curl_cffi` & T2 zero-tab MV3 SW fetch) | **`~370 ms` p50**, `0` tabs |
| **Popular sites (171+ adapters)** | `fmu opencli` / `cua.opencli()` ([`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI) via FMU MV3 CDP relay) | `0` extra extensions/daemons; `0` tabs (public) |
| **YouTube & Bilibili videos** | `youtube_transcript_api` + oEmbed / `yt-dlp --skip-download` | `~1.5s`, zero browser tab |
| **Public web discovery** | Native `search_web` first, open only the chosen target URL | Zero SERP clicking |
| **Public / localhost dev QA** | `fmu` headless + `setViewport()` + `layoutAudit()` + `errors()` | **`49–198 ms` p50** |
| **Logged-in Chrome & extensions** | `fmu` MV3 bridge (`ws://127.0.0.1:19222/ext`) in `"Agent"` tab groups | **`90.5 ms` p50** (field) |
| **Native macOS apps & `<canvas>`** | `fmu` Swift `AXObserver` daemon + Apple Silicon `Vision.framework` OCR | **`<1 ms`** dirty diff, `0` vision tokens |
| **Forms, logins, checkout & 2FA** | `fmu` `tab.prepareAutofill()` + [`agent-autofill`](https://github.com/lifan-builds/agent-autofill) (`--with-autofill`) | **1-turn** `@uid` match + zero-FDA SMS/email OTP |
| **CAPTCHA / anti-bot gates** | Autonomous in-page solving in visible Chrome, same-tab human handoff as fallback | Turnstile/Cloudflare checkbox clicks, free local reCAPTCHA image-grid solving, optional solver service |

### Agent Hands + Vault: 1-Turn Autofill & Zero-FDA 2FA (`--with-autofill`)

Pair `faster-mac-use` (background hands) with **[`agent-autofill`](https://github.com/lifan-builds/agent-autofill)** (OS Keychain-encrypted vault, Chrome profile intake, and zero-Full-Disk-Access Mac Messages / email 2FA) in one command:

```bash
uvx --from faster-mac-use fmu setup --antigravity --with-autofill
```

Instead of spending 5–7 turns scraping `<input>` attributes and mapping DOM selectors, `tab.prepareAutofill(purpose)` (or `fmu autofill-plan`) extracts value-free form descriptors (`uid`, `field_id`, `label`, `name`, `autocomplete`, `type`, `placeholder`), OTP/credential/financial handoffs, and submit-button gates in a single call:

```javascript
// Turn 1 (cua): Open or attach to tab and extract value-free @uid descriptors + OTP/submit gates
const tab = await cua.createBrowserTab("chrome", "https://shop.example.com/checkout", { sessionLabel: "Checkout" });
return await tab.prepareAutofill("checkout");

// Vault preflight: pass plan.match_form_fields_args -> match_form_fields (@uid preserved on every row)
//                  -> request_profile_fields (or request_messages_auth_code for plan.otp_handoff)

// Turn 2 (cua): Batch-fill matched @uid controls; refuses to click submit controls before user confirmation
return await tab.applyAutofill(matchedRows, approvedValues).diff();
```

### Autonomous CAPTCHA Solving & Same-Tab Handoff

FMU detects rendered reCAPTCHA, hCaptcha, Cloudflare challenge/Turnstile, FunCaptcha/Arkose, GeeTest, Friendly Captcha, MTCaptcha, DataDome, AWS WAF, and common CAPTCHA interstitials from inside the page, and **solves checkbox-stage reCAPTCHA/hCaptcha/Turnstile autonomously where they stand** — the same in-page solving model browser-use ships in its cloud browser, running locally in your real Chrome. No solver API key needed for checkbox solving, no agent branching: ordinary `waitFor` does it.

```javascript
const tab = await cua.createBrowserTab("chrome", "https://example.com/form", { handoff: true });
await tab.click("Submit");
return await tab.waitFor({
  selector: "#results",
  timeoutMs: 10000,
  captchaHandoffTimeoutMs: 120000,
}).diff();
```

When a challenge appears in visible MV3/CDP Chrome, `waitFor` autonomously:

1. **Soft-solves**: fires a trusted CDP click on the widget checkbox (reCAPTCHA/hCaptcha/Turnstile, including Turnstile's closed-shadow widget and Cloudflare's "Just a moment" page) — in a warm real-Chrome profile this passes most rendered checkbox challenges outright;
2. **Solver service** (optional, paid): if the challenge survives `captchaSolveGraceMs` (default 8000 ms) and a key is configured, extracts the sitekey and page parameters, submits a task to your own CapSolver/2Captcha/Anti-Captcha/CapMonster account, injects the returned token into the same page, and fires provider callbacks. Covers reCAPTCHA v2 (+ Enterprise) and Turnstile widgets; none of these providers solve hCaptcha any more;
3. **Local vision** (optional, free): for reCAPTCHA image grids, FMU reads the challenge frame and clicks the tiles chosen by [vision-ai-recaptcha-solver](https://github.com/DannyLuna17/VisionAIRecaptchaSolver)'s YOLO models, which run in an isolated `~/.fmu/captcha-vision` venv. Enable with `fmu setup --captcha-vision` (~1.2 GB; no API key). Runs after the solver service when both are configured, or on its own without a key;
4. **Agent vision** (fallback, reCAPTCHA grids): if the grid is still open, the step returns the prompt and a ~400 px grid screenshot to the driving agent, which answers with `tab.captchaTiles([...])` (1-based, row-major; `verify:false` for dynamic grids, `reload:true` for a new grid). FMU clicks, verifies, and returns `solved` or the next round. Opt out with `agentVision:false`;
5. **Human handoff** (fallback): otherwise waits up to `captchaHandoffTimeoutMs` (default 120000 ms) for visible completion in the pinned same-session tab, then resumes with a fresh timeout.

```javascript
// Explicit primitive, browser-use style — full pipeline on demand:
await tab.solveCaptcha(120000);           // solved via checkbox-click | solver-service | local-vision | human-handoff, or an agent-vision grid handoff
await tab.captchaTiles([2, 5, 9]);        // answer an agent-vision round
await tab.solveCaptcha({ useSolver: false });  // clicks + human handoff only
```

Solver configuration: `fmu setup --captcha-solver capsolver` prompts for the key (or reads it from stdin), validates it with the provider's balance API, and saves `~/.fmu/captcha_solver.json` → `{"provider": "capsolver", "api_key": "..."}` or env (`FMU_CAPTCHA_SOLVER` + `CAPSOLVER_API_KEY`/`TWOCAPTCHA_API_KEY`/`ANTICAPTCHA_API_KEY`/`CAPMONSTER_API_KEY`/`FMU_CAPTCHA_API_KEY`; `FMU_CAPTCHA_SOLVER_HOST` for compatible/self-hosted endpoints). Solver tasks are paid for by your own third-party account and run against your real session — the same self-managed solver flow browser-use documents for `solveCaptchas:false` users.

Controls: `captchaSolve: false` per-step disables autonomous solving, `captchaHandoff: false` restores immediate fast-fail, headless sessions fast-fail by default (use explicit `solveCaptcha` for headless solver flows). `captchaStatus()` and `waitForCaptchaClear()` remain for explicit branching. FMU never refreshes or replaces the challenge and never uses a browser other than your real session.

### 7-Day Real-World Production Telemetry (`fmu --perf 7`)

Measured across **16,190 live calls** in daily Antigravity usage (not synthetic toy prompts):
- **Compact diff / unchanged hit rate:** **`79.2%`** (`9,535` unchanged + `3,052` diffs vs `3,313` snapshots; `884.4` avg tokens/call).
- **Median latency by surface:** **`90.5 ms`** logged-in Chrome MV3 (`13,832` calls) · **`197.9 ms`** headless Playwright (`961` calls) · **`372–374 ms`** zero-tab `headlessify` HTTP & MV3 fetch (`238` calls) · **`374.9 ms`** native macOS AX (`1,107` calls).
- **Batched execution:** `15,286` stateful REPL turns + `555` step batches + `82` parallel multi-cursor calls + `3,754` cached strict-CSP escalations.

## Benchmarks

Cumulative input tokens and engine time across five workloads. Raw JSON, per-turn traces, and the runner live in [`benchmarks/`](https://github.com/lifan-builds/faster-mac-use/tree/main/benchmarks) and the [benchmark report](https://github.com/lifan-builds/faster-mac-use/blob/main/docs/architecture_and_benchmarks.md); rerun them locally with `PYTHONPATH=src python3 benchmarks/run_benchmarks.py` or inspect every turn in the [interactive benchmark explorer](https://clifan.com/faster-mac-use/).

![Faster Mac Use 3-Cursor Parallel Swarm vs @playwright/mcp Live Token Counter](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/swarm-vs-mcp-demo.svg)

| Workload | `faster-mac-use` (Cumulative Tokens / Engine Time) | OpenAI Codex `cua_repl` Ref | `@playwright/mcp` / Stacked MCPs | Anthropic Pixel CUA |
| :--- | :--- | :--- | :--- | :--- |
| **A. Enterprise SaaS Console (10 ops)** | **1,290 tok / 94 ms** (Native WebMCP)<br>**1,290 tok / 97 ms** (Virtual WebMCP Macro)<br>**2,024 tok / 133 ms** (DOM Diff) | 5,732 tok / 359 ms | 231,125 tok / 1,850 ms | 83,215 tok / 3,400 ms |
| **B. macOS Native Calculator (11 ops)** | **1,264 tok / 395 ms** (`< 1 ms` `AXObserver` diff) | 1,502 tok / 554 ms | 48,477 tok / 12,718 ms (`ocu`) | n/a |
| **C. Hybrid Web + macOS (14 ops)** | **2,179 tok / 335 ms** | 2,437 tok / 568 ms | 129,010 tok / 3,200 ms | n/a |
| **D. 3-Agent Multi-Cursor Swarm (25 ops)** | **1,510 tok / 326 ms** (2 turns) | 15,923 tok / 1,122 ms (6 turns) | 293,950 tok / 4,850 ms | 430,800 tok / 7,600 ms |
| **E. Long-Horizon 30-Op + Window OCR** | **4,584 tok / 494 ms** (0 vision tok) | 8,355 tok / 942 ms | 400,725 tok / 6,100 ms | 620,535 tok / 9,200 ms |

During benchmark runs, [`BackgroundIntrusionGuard`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/guard.py) polls CoreGraphics cursor coordinates and `lsappinfo front` at 50 Hz and verifies `0.0 px` of cursor movement and `0` focus changes.

## Replay what your agent did

Set `FMU_TRACE` to record any CLI or MCP session, then render a self-contained HTML player or looping SVG for pull requests and bug reports. Each frame draws `@u`/`@a` element bounds, colors added, changed, and removed elements, and shows per-step latency and token counts.

```bash
export FMU_TRACE=~/fmu-run.jsonl
# ... let your agent work ...
fmu replay ~/fmu-run.jsonl              # -> ~/fmu-run.html (left/right arrows to step, space to play)
fmu replay ~/fmu-run.jsonl -o run.svg   # looping animated SVG
fmu replay ~/.fmu/logs/perf-2026-11-26.jsonl   # perf logs render as a latency timeline
```

![fmu replay of example.com and Calculator 7 × 6 with @uid bounds and latency HUD](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/replay-demo.svg)

## Headlessify repeated websites (`fmu headlessify` & `fmu site`)

Browser DOM interaction is great for discovery and fallback, not steady-state repetition. `fmu` automatically learns verified read-only JSON endpoints into shareable, secret-scrubbed site adapters (`~/.fmu/sites/<domain>.yaml`) across a 5-tier ladder (**T0** official CLI/WebMCP → **T1** direct `curl_cffi` HTTP → **T2** zero-tab Chrome MV3 `cua.fetch()` → **T3** in-tab `tab.fetch()` → **T4** compiled macro):

```bash
# Rank repeated high-cost browser hosts from ~/.fmu/logs/perf-*.jsonl (suggests project-local vs global skills)
fmu headlessify suggest --days 14

# Probe an endpoint across T1 HTTP -> T2 zero-tab MV3 fetch -> T3 tab fetch and save a verified adapter
fmu headlessify probe https://linux.do/latest.json

# Watch a manual Chrome flow once, scrub secrets, and synthesize verified read-only site actions
fmu headlessify watch https://example.com

# Run a headlessified site action (write actions preview first and require --confirm-write)
fmu site linux-do latest --limit 10 --json

# Export/import shareable secret-audited adapters, or scaffold a user-approved skill into a project folder
fmu site export linux-do -o linux-do.yaml
fmu headlessify skill linux.do --project /path/to/your-project
```

- **Automatic read-only learning, user-approved skills:** `fmu` auto-learns safe read-only JSON adapters in the background (strictly skipping banking/auth/checkout hosts and mutating requests), while recurring sites surface a skill suggestion (`# headlessify_skill_suggest`) and write `SKILL.md` + `adapter.yaml` + `scripts/run.py` into the user's project folder (or `~/.agents/skills/`) only after explicit approval.
- **Zero-tab authenticated fetch:** Call `await cua.fetch(url)` inside the `cua` REPL to execute `fetch(url, { credentials: "include" })` inside Chrome's MV3 service worker with full Chrome cookies and TLS—zero tabs opened, zero DOM tokens.

### Run 171+ OpenCLI adapters through FMU's existing MV3 extension (`fmu opencli`)

Instead of reinventing adapters for popular public and signed-SPA websites (`bilibili`, `xiaohongshu`, `twitter`, `reddit`, `v2ex`, `linux-do`, `1point3acres`, `hackernews`, etc.), `fmu opencli` (and `cua.opencli(...)` inside the REPL) runs all **1,291 commands across 171+ [`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI) adapters** (Apache-2.0) directly through FMU's existing MV3 Chrome extension via an ephemeral localhost `OPENCLI_CDP_ENDPOINT` relay ([`src/fmu/cdp_relay.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/cdp_relay.py)):

```bash
# List available OpenCLI commands (0 tabs)
fmu opencli list

# Public commands never connect to Chrome (0 tabs opened, ~1.7s)
fmu opencli hackernews top --limit 2

# Authenticated / signed-SPA commands lazily open 1 background "Agent" tab & auto-close it
fmu opencli bilibili creator-stats BV1pFkrzkENm
```

- **Zero second extension, zero OpenCLI daemon:** Reuses FMU's live `:19222/ext` bridge with opt-in `cdpSubscribe` / `cdpEvent` forwarding, preserving `0.0 px` cursor drift and zero Chrome 144 consent modals.
- **Use `fmu site` for hot loops, `fmu opencli` for breadth:** High-frequency workflows (e.g., `member.bilibili.com` creator analytics) run in `~0.4–0.8s` with `0` tabs via `fmu site` (`mv3_fetch`), while `fmu opencli` gives instant coverage across 171+ community-maintained sites without maintaining custom YAML for each one.

## How `faster-mac-use` works

- **Logged-in Chrome without popups ([`browser_engine.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/browser_engine.py), [`extension/background.js`](https://github.com/lifan-builds/faster-mac-use/blob/main/extension/background.js))**: An outbound MV3 extension bridge (`ws://127.0.0.1:19222/ext`) drives unfocused tabs inside per-session `"Agent"` tab groups without triggering Chrome 144 `DevToolsActivePort` modal prompts. For public or local dev pages, `mode: "headless"` runs in a background Playwright worker with focus and lifecycle emulation. Agents can also list and toggle Chrome extensions (`cua.listExtensions()`, `cua.setExtensionEnabled()`), fill cross-origin payment/auth iframes via trusted CDP input, edit rich-text `contenteditable` surfaces without touching the clipboard, and upload files via `DOM.setFileInputFiles` without opening `NSOpenPanel`.
- **Sub-millisecond macOS Accessibility & 0-vision-token OCR ([`fmu_ax.swift`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/native/fmu_ax.swift), [`mac_engine.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/mac_engine.py))**: A warm universal2 Swift daemon (`/tmp/fmu-ax.sock`) caches `AXUIElement` handles and subscribes to `AXObserver` dirty-subtree notifications on a dedicated `CFRunLoop` thread so follow-up diffs return in under 1 ms. Built-in Apple Silicon `Vision.framework` OCR (`await tab.ocr()`, `await app.ocr()`) turns `<canvas>` and custom window text into clickable `@ocr1..@ocrN` targets at zero image tokens, alongside an optional non-activating floating Live View PiP monitor and menu bar `Stop` / `Resume` (`fmu --live-view on|off`, `fmu --stop`).
- **Stateful Python/JS REPL, 2026 W3C WebMCP & context compaction ([`cua_runtime.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/cua_runtime.py), [`browser_runtime_js.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/browser_runtime_js.py))**: Exposes a single `cua` MCP tool (`268`-token schema) supporting stateful REPL scripts (`cua.createBrowserTab`, `cua.getTab`, `cua.getApp`, `cua.fetch`, `cua.runSite`, `cua.opencli`), declarative `steps` batches, 2026 W3C WebMCP (`document.modelContext` / `navigator.modelContext`, Chrome `navigator.modelContextTesting`, declarative `<form toolname>`, and `window.__fmu.listWebMcpTools()`), reusable per-domain Virtual WebMCP macros (`~/.fmu/macros/`), concurrent swarms (`{"parallel": [...]}`), and 18-token tombstones that mask superseded snapshots so long runs stay linear in tokens.

## Install and CLI usage

### Windows development build (PowerShell)

Use an interactive Windows desktop with Python 3.11 and [uv](https://docs.astral.sh/uv/). From this checkout on `feat/windows-support`:

```powershell
uv venv --python 3.11
uv pip install -e .
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\fmu.exe --version
'{"code":"let tab = await cua.createBrowserTab(\"headless\", \"https://example.com\"); return await tab.snapshot();"}' | .\.venv\Scripts\fmu.exe
```

Windows dependencies (`comtypes`, Pillow and WinRT OCR packages) install automatically through platform markers. No Swift or MSVC compilation is required. For native inspection, open the target application and pass its window title or executable name, for example `' {"surface":"app","app":"notepad"} ' | .\.venv\Scripts\fmu.exe` after opening Notepad.

Run `.\.venv\Scripts\fmu.exe setup --antigravity` on Windows. The installer writes an absolute command for the current environment, so the desktop host does not require virtualenv activation or a manual path edit. `python -m fmu` is also supported. Prefer JSON on stdin in PowerShell.

Native acceptance fixtures deliberately set foreground focus and cursor position. Run them only on a dedicated idle test desktop with `FMU_INTERACTIVE_TEST_DESKTOP=1`, never on a desktop in active use. This gate does not affect normal FMU background operations.

To reuse a logged-in Chrome or Edge session, enable Developer mode at `chrome://extensions` or `edge://extensions` and load this checkout's `extension/` directory as an unpacked extension. Start the runtime and check the bridge:

```powershell
'{"code":"return await cua.getBridgeStatus();"}' | .\.venv\Scripts\fmu.exe
```

The bridge should report `connected=true`. Use `mode="extension"` (or `cua.createBrowserTab("extension", url)`) for this channel. Allow access to file URLs in the extension's settings when uploading local files. Headless mode requires no extension.

Native Windows actions use UI Automation patterns and explicitly supported background Win32 control messages. Unsupported custom controls raise `UnsupportedBackgroundControlError`; the backend does not fall back to global keyboard/mouse injection. Screenshots require non-minimized windows; protected content and some GPU-rendered applications may not support `PrintWindow`. Elevated applications are subject to UIPI, OCR requires an installed Windows OCR language pack, and macOS Live View/Continuity features are unavailable. Multi-monitor DPI and elevated-window behavior still require manual hardware validation. See the [design and boundaries](docs/windows-port-design.md) and [current test evidence](docs/windows-validation.md).

### macOS installation

Install `fmu` permanently with `uv`, `pip`, or Homebrew (first macOS run compiles the universal2 `fmu-ax` helper automatically):

```bash
uv tool install faster-mac-use      # or: pip install faster-mac-use
# From source: git clone https://github.com/lifan-builds/faster-mac-use.git && cd faster-mac-use && pip install -e .
# Homebrew:    brew install --Formula ./Formula/faster-mac-use.rb
```

Once installed globally, you can run `fmu setup --antigravity --use-installed-bin` or invoke `fmu` directly from the shell.

**Automatic updates & skill/plugin sync:** Enabled by default for `uvx`, `uv tool`, `pipx`, and writable `pip` installs — `fmu` refreshes the package in a detached background worker (zero startup latency, offline-safe) and automatically re-syncs already-installed skills/plugins when a newer version boots (skipped on local `git` checkouts, Homebrew/system installs, and CI). Run `fmu update` (`fmu update --check` to check only) to upgrade immediately, or set `DISABLE_AUTOUPDATER=1` or `FMU_NO_AUTO_UPDATE=1` to opt out (`FMU_NO_UPDATE_CHECK=1` disables checks too). Claude Code users can also subscribe via the bundled native marketplace (`.claude-plugin/marketplace.json`).

### Load the bundled Chrome MV3 extension (for logged-in Chrome tabs)

Headless mode (`"headless"`) works out of the box with no extension. To drive your logged-in Chrome tabs (`"chrome"`) without Chrome 144 `DevToolsActivePort` prompts, load the bundled unpacked MV3 extension once:

1. Locate the bundled extension directory:
   ```bash
   # From a pip or editable install:
   python3 -c "import fmu.extension; print(list(fmu.extension.__path__)[0])"
   # From a `uv tool install faster-mac-use` install:
   "$(head -n1 "$(command -v fmu)" | sed 's/^#!//')" -c "import fmu.extension; print(list(fmu.extension.__path__)[0])"
   # From a git checkout: use ./extension directly
   ```
2. Open `chrome://extensions` in Chrome and toggle **Developer mode** on (top right).
3. Click **Load unpacked** and select that `extension` directory (containing `manifest.json` and `background.js`).
4. (Optional, for local `file://` upload workflows) Click **Details** on *Faster Mac Use — Agent Bridge* and enable **Allow access to file URLs**.

Now you can run logged-in Chrome, headless, and macOS AX commands directly:

```bash
# Stateful cua REPL: open a tab, record a reusable WebMCP macro, and close agent-opened tabs when done
fmu '{"code":"tab = cua.createBrowserTab(\"chrome\", \"https://example.com\", sessionLabel=\"Docs\"); tab.saveMacro(\"more_info\", [{\"op\": \"click\", \"uid\": \"More information\"}], \"Open More info\"); cua.closeMyTabs()"}'

# Multi-cursor parallel execution across Chrome tabs and native macOS apps
fmu '{"parallel":[{"agent":"web-1","code":"t = cua.createBrowserTab(\"headless\", \"https://example.com\"); t.move(\"More information\")"},{"agent":"mac-1","code":"a = cua.getApp(\"Calculator\"); a.pressKey(\"escape\").click(\"8\")"}]}'

# Inspect 7-day p50/p95/p99 latency, sub-phase breakdowns, and token telemetry (~/.fmu/logs)
fmu --perf 7
```

### Multiple agents on one Mac

The warm daemon reads each caller's PID over the Unix socket (`LOCAL_PEERPID`) and walks up to the owning harness (Antigravity, Claude Code, Codex, Devin, Gemini, Cursor):
- **Isolated tab namespaces and groups**: Sessions get distinct IDs (`devin1:t1`, `codex1:t1`) and color-coded Chrome tab groups titled `Harness · project` (or `sessionLabel` when passed from multi-conversation MCP hosts).
- **Safe tab cleanup**: `cua.closeMyTabs({keep: [...]})` and `{"closeAgentTabs": true}` close only tabs opened by that session. Calling `tab.close()` on a user-opened tab detaches without closing the user's tab unless `force=True` is passed.

### Platform scope & tests

- Native `fmu-ax` accessibility and `Vision.framework` OCR require macOS (Apple Silicon / macOS 14+ recommended) and Accessibility permission.
- Driving logged-in Chrome tabs without `DevToolsActivePort` modals uses the bundled unpacked MV3 extension (`extension/`); headless mode works without the extension.

```bash
python3 tests/test_fmu.py
python3 tests/test_headlessify.py
python3 tests/test_opencli_relay.py
python3 tests/test_doc_contracts.py
PYTHONPATH=src python3 benchmarks/run_benchmarks.py
python3 benchmarks/run_captcha_benchmark.py --repeat 3 --strict
```

## Community

Thanks to the [LINUX DO](https://linux.do) open-source developer community for discussions and feedback.

## License

Open source under [AGPL-3.0-only](https://github.com/lifan-builds/faster-mac-use/blob/main/LICENSE), with the Section 7 attribution terms in [ATTRIBUTION.md](https://github.com/lifan-builds/faster-mac-use/blob/main/ATTRIBUTION.md), summary notices in [NOTICE](https://github.com/lifan-builds/faster-mac-use/blob/main/NOTICE), and trademark rules in [TRADEMARKS.md](https://github.com/lifan-builds/faster-mac-use/blob/main/TRADEMARKS.md). Under AGPL-3.0 Section 13, anyone modifying or hosting this software for remote network interaction (including Remote MCP endpoints or cloud browser services) must prominently offer users the Complete Corresponding Source under `AGPL-3.0-only`. The standalone `browser-routing` skill documentation (`src/fmu/bundle/skills/browser-routing/` and `.agents/skills/browser-routing/`) is separately licensed under `MIT`. Copies and modified versions must keep this credit in their README and `--version`, About, or MCP `serverInfo` output, mark their changes, and may not use the `Faster Mac Use`, `faster-mac-use`, `fmu`, or `lifan-builds` marks without written permission:

> Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)

Copyright © 2026 [lifan-builds](https://github.com/lifan-builds). Pull requests are welcome under [CONTRIBUTING.md](https://github.com/lifan-builds/faster-mac-use/blob/main/CONTRIBUTING.md) with a one-time [CLA](https://github.com/lifan-builds/faster-mac-use/blob/main/CLA.md). For licensing outside AGPL, open an issue.

<!-- mcp-name: io.github.lifan-builds/faster-mac-use -->

### Windows Live View

Windows has a native, opt-in non-activating preview panel. Use `cua.liveView(true)` or `{"liveView": true}` through MCP, or `fmu --live-view on`; use `false` / `off` to hide it. It shows browser/native previews, the current agent and operation, and a virtual cursor. Stop/Resume, zoom, a draggable header, tray controls, session management and native-target highlighting are provided. Hide preserves automation; Quit closes the UI and runtime. `dumpUiSnapshots` exports status and available images.

It does not restore minimized targets or fall back to foreground input. Capture limitations are explicit. Visible acceptance runs only on the dedicated CI desktop. See [Windows UI coverage](docs/windows-ui-parity.md).

`liveView` reports the saved preference; `visible` reports the helper's last observed state and may lag a toggle until its next approximately 200ms refresh. Hiding keeps the tray helper available; Quit exits it and the runtime. Cold-start failures include a boot log path and stderr summary. Full tracebacks are retained in `daemon-boot/` beside the runtime discovery path (`%LOCALAPPDATA%\fmu\daemon-boot\` by default on Windows).
