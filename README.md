# Faster Mac Use (`fmu`)

[中文说明 (README_ZH.md)](README_ZH.md)

> **Windows port preview:** this contribution branch adds a native Windows backend alongside macOS, including opt-in Live View and tray controls. Install from this checkout using the instructions below; the PyPI commands in the upstream quickstart do not install this branch. The December 2 Windows follow-up passed 160 isolated CI tests; the installed Antigravity MCP also passed real Chrome verification with zero cursor movement and focus changes. Earlier macOS acceptance passed 74 tests. See the [validation report](docs/windows-validation.md) for exact versions and remaining hardware checks.

[![PyPI](https://img.shields.io/pypi/v/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![Downloads](https://img.shields.io/pypi/dm/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![GitHub stars](https://img.shields.io/github/stars/lifan-builds/faster-mac-use?style=flat)](https://github.com/lifan-builds/faster-mac-use/stargazers) [![Glama Score](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use/badges/score.svg)](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use) ![Python](https://img.shields.io/badge/python-3.10%2B-blue) ![macOS](https://img.shields.io/badge/platform-macOS-lightgrey)

**Drive signed-in Chrome, 171+ zero-tab site CLIs, and native macOS apps in the background while you keep typing — 0.0 px cursor drift, 0 Chrome 144 popups, 78%–94% fewer tokens.**

```sh
npx skills add lifan-builds/faster-mac-use   # 4 MIT agent skills for Claude Code, Cursor, Codex, OpenClaw
uvx faster-mac-use mcp                       # start stdio MCP server (or: brew install lifan-builds/tap/fmu)
```

> **Copy Prompt for Claude Code / Cursor / Codex / Any Agent:**
> `Install faster-mac-use (npx skills add lifan-builds/faster-mac-use and uvx faster-mac-use mcp), verify with fmu doctor, and use fmu for background Chrome, zero-tab site CLIs, and native Mac apps.`

**[▶ Watch 4-Way Live Race & Explore 186 Site CLIs (Zero Install) → clifan.com/faster-mac-use](https://clifan.com/faster-mac-use/)**

[![Real 1×-speed Mac split-screen capture: live coding on the left while fmu drives signed-in Chrome and native macOS apps in the background with 0.0 px cursor drift](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/fmu-background.webp)](https://clifan.com/faster-mac-use/)

> Local-tool AGPL note: running `fmu` locally as a CLI or MCP server [does not apply AGPL to your proprietary code](https://www.gnu.org/licenses/agpl-3.0.html#section2). Top-level [`skills/`](skills/), [`sites/*.yaml`](sites/), and the [`npx` launcher](npm/faster-mac-use/) are **MIT** and exempt from `CLA.md`.

- **Zero intrusion** — Outbound Chrome MV3 `"Agent"` tab groups + warm Swift `AXObserver` daemon. Across [five workloads](#benchmarks), we measured **0.0 px cursor drift and zero focus steals** with **zero Chrome 144 consent popups**.
- **Zero-tab speed** — Batch actions in one `cua` script or graduate repeated sites to `fmu site` / `fmu opencli` (`171+` adapters). [Median calls](#compare-tools): **84.5 ms** headless, **137.8 ms** native AX, **300.2 ms** zero-tab HTTP, **540 ms** signed-in Chrome.
- **78%–94% fewer tokens** — **404.3 avg tokens/call** across 23,186 field calls; **5,161 tok** vs. `agent-browser` (`23,288`) and `Playwright MCP` (`231,305`) on the [10-step web benchmark](#benchmarks).

[Live Playground](https://clifan.com/faster-mac-use/) · [3-Line Recipes](#try-the-cli) · [4 MIT Skills](skills/) · [Starter Sites](sites/) · [Connect an Agent](#connect-an-agent) · [Benchmarks](#benchmarks)

[Route matrix](docs/routes.md) · [Background demo notes](docs/background-demo.md) · [FMU vs Cua Driver](benchmarks/paired/README.md)

## Try the CLI

Install with `uv tool install faster-mac-use` or `brew install lifan-builds/tap/fmu`. For a single command, replace `fmu` with `uvx faster-mac-use`.

```sh
# 1. Run 171+ popular sites (HN, Bilibili, Reddit, XHS, V2EX) in 1 line — 0 extra extensions or daemons
fmu opencli hackernews top --limit 5

# 2. Turn any repeated URL into a 0-tab, ~300 ms CLI adapter (or import starter sites/*.yaml)
fmu headlessify probe https://linux.do/latest.json && fmu site linux-do latest --limit 5

# 3. Once Accessibility is enabled, calculate 7 × 6 in the background
fmu app Calculator click 7 Multiply 6 Equals
```

For headless browser interaction (`fmu open <url>`, `fmu snapshot -i`, `fmu click @u2`, `fmu diff`, `fmu close`), actions return `+/~/-` deltas immediately so consecutive `diff` calls return `unchanged` in `~2 ms`. Homebrew 7 requires reviewing and trusting the [full formula](https://github.com/lifan-builds/homebrew-tap/blob/main/Formula/faster-mac-use.rb) once with `brew trust --formula lifan-builds/tap/faster-mac-use`.

### First run and permissions

Run `fmu onboard` in the terminal or `fmu onboard --web` to open the local `/setup` page. Choose `web`, `chrome`, `native` or `capture`. To check just the web environment without permission prompts, run `fmu doctor --task web`.

- **Public web and signed-in Chrome** need neither Accessibility nor Screen Recording. If no browser is available for headless use, run `uvx playwright install chromium`. For signed-in Chrome, run `fmu extension install`, enable **Developer mode** in `chrome://extensions` and **Load unpacked** from `~/.fmu/extension`. Check with `fmu doctor --task chrome`.
- **Native apps** need Accessibility and Xcode Command Line Tools for the first helper build. Request access on the setup page or run `fmu doctor --task native --fix --only ax --wait`. Check which app macOS names in Privacy & Security → Accessibility or System & App Protection Overrides. It may be your terminal or IDE. Allow it only if you trust it.
- **Window capture and pixel OCR** need Screen Recording. Request it separately with `fmu doctor --task capture --fix --only capture --wait`. Standard Accessibility actions work without it.

Run `fmu tabs status` to inspect agent-owned Chrome tabs across profiles. Preview cleanup with `fmu tabs cleanup --dry-run`.

## Connect an agent

For a **stdio MCP** client, set the command to `uvx` and pass `faster-mac-use` and `mcp` as separate arguments. The process waits for the client on stdin. For clients with an `mcpServers` config, merge this entry.

```json
{"mcpServers":{"faster-mac-use":{"command":"uvx","args":["faster-mac-use","mcp"]}}}
```

| Client | Setup |
| --- | --- |
| Claude Code | `claude mcp add faster-mac-use -- uvx faster-mac-use mcp` |
| Codex | `codex mcp add faster-mac-use -- uvx faster-mac-use mcp` |
| Cursor / Windsurf | Add the stdio entry above to the client's MCP settings. |
| OpenClaw | Use the shell commands above or configure a stdio MCP bridge. |
| Antigravity | `uvx faster-mac-use setup --antigravity` installs the plugin, MCP config, skill and routing rule under `~/.gemini/config/plugins/faster-mac-use/`. Start a new turn to load it. |
| DeepSeek Harness | `uvx faster-mac-use setup --dsh` adds the shared skill and registers MCP in the desktop profile. |

For the bundled [browser-routing skill](.agents/skills/browser-routing/SKILL.md), run `uvx faster-mac-use setup --all`. Add `--with-autofill` to include [Agent Autofill](https://github.com/lifan-builds/agent-autofill). Preview the files with `--dry-run`.

## Compare tools

| Tool | Typical workflow | What changes with FMU |
| --- | --- | --- |
| **Faster Mac Use** | Logged-in Chrome DOM and native macOS Accessibility (AX) in one session | The [local replay](docs/background-demo.md) shows **0.0 px** cursor drift, a **2.0 ms** warm diff and an HTTP result of **~8 tokens**. |
| [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) | Inspect a live browser with DevTools | Use the outbound MV3 bridge for **zero Chrome 144 remote-debugging consent popups** on that path. |
| [agent-browser](https://github.com/vercel-labs/agent-browser) | Act on accessibility references from the shell | `snapshot` and `diff` share stable IDs. The field sample averaged **404.3 estimated tokens/call**. |
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) | Navigate with accessibility snapshots | Request only changed rows after the first snapshot. See the [10-operation comparison](#benchmarks). |
| [Browser Use](https://github.com/browser-use/browser-use) | Run an AI browser agent | Keep planning in your existing agent and call FMU for each action. |
| [OpenCLI](https://github.com/jackwener/OpenCLI) | Run site-specific commands | `fmu opencli` bridges **171+ sites** through the same extension. Learned `fmu site` HTTP reads opened **zero tabs** at **300.2 ms** median. |
| [Peekaboo](https://github.com/openclaw/Peekaboo) | Inspect native Mac apps and screen content | Switch between AX controls, local OCR and browser DOM in one request. |
| [Cua](https://github.com/trycua/cua) | Automate desktops or run a VM | Work directly in your Mac's existing apps and browser profile. |

The numbers above come from FMU measurements. The other projects' links describe their workflows. In a seven-day sample ending **December 13, 2026**, `fmu --perf 7` recorded **23,186 calls**. Of the recorded snapshot modes, **77.5%** were diffs or unchanged. Median times were **84.5 ms** headless, **137.8 ms** native AX, **540.0 ms** live MV3 and **375.0 ms** for zero-tab MV3 fetch. Performance logs stay on your Mac.

### [What's new in v1.0.2](CHANGELOG.md#102-2026-12-16)

- When Accessibility misses a label, a named click can use fresh OCR from that window. An immutable `SnapshotToken` ties the target to its window and snapshot so FMU can reject stale or ambiguous clicks.
- The v2 tab ledger separates Chrome profiles and survives restarts. Cleanup handles idle tabs and exited owners. A user-touched CAPTCHA handoff stays protected until the owner is confirmed dead, the hold expires and the grace period passes.
- Use `fmu onboard --task native` for a guided check and `fmu update` for an explicit upgrade. Regular CLI and MCP calls read cached update hints.
- The repository adds four MIT skills, ten starter adapters, an npm launcher and Agent Autofill Core guidance. Tests run in an isolated home, and release automation aligns ten manifests and pins Homebrew to the verified PyPI source archive.

## Why Bundle `faster-mac-use` + `browser-routing`?

Shipping a fast MCP engine alone is only half the harness. Without a routing skill, agents still fall back to slow built-in browser subagents, launch a full browser just to read a YouTube transcript or search Google, insert blind `wait(3000)` sleeps, re-read full DOM dumps instead of `.diff()`, and leave orphan tabs behind.

Pairing **`faster-mac-use`** (the engine) with **[`browser-routing`](.agents/skills/browser-routing/SKILL.md)** (the routing contract) fixes both sides:

| Task | Route chosen by `browser-routing` | Typical speed / footprint |
| --- | --- | --- |
| **APIs, Git, structured data** | Native CLI / API / MCP connector (`gh`, `curl`, local MCPs) | `0` browser tokens |
| **Repeated / headlessified sites** | `fmu site` / `cua.fetch()` (auto-learned T1 `curl_cffi` & T2 zero-tab MV3 SW fetch) | **`300–375 ms` p50**, `0` tabs |
| **Popular sites (171+ adapters)** | `fmu opencli` / `cua.opencli()` ([`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI) via FMU MV3 CDP relay) | `0` extra extensions/daemons; `0` tabs (public) |
| **YouTube & Bilibili videos** | `youtube_transcript_api` + oEmbed / `yt-dlp --skip-download` | `~1.5s`, zero browser tab |
| **Public web discovery** | Native `search_web` first, open only the chosen target URL | Zero SERP clicking |
| **Public / localhost dev QA** | `fmu` headless + `setViewport()` + `layoutAudit()` + `errors()` | **`84.5 ms` p50** |
| **Logged-in Chrome & extensions** | `fmu` MV3 bridge (`ws://127.0.0.1:19222/ext`) in `"Agent"` tab groups | **`540.0 ms` p50** (field) |
| **Native macOS apps & `<canvas>`** | `fmu` Swift `AXObserver` daemon + Apple Silicon `Vision.framework` OCR | **`<1 ms`** dirty diff, `0` vision tokens |
| **Forms, logins, checkout & 2FA** | `fmu` `tab.prepareAutofill()` + [`agent-autofill`](https://github.com/lifan-builds/agent-autofill) (`--with-autofill`) | **1-turn** `@uid` match + zero-FDA SMS/email OTP |
| **CAPTCHA / anti-bot gates** | Autonomous in-page solving in visible Chrome, same-tab human handoff as fallback | Turnstile/Cloudflare checkbox clicks, free local reCAPTCHA image-grid solving, optional solver service |

### Agent Hands + Vault: 1-Turn Autofill & Zero-FDA 2FA (`--with-autofill`)

Pair `faster-mac-use` (background hands) with **[`agent-autofill`](https://github.com/lifan-builds/agent-autofill)** (OS Keychain-encrypted vault, Chrome profile intake, and zero-Full-Disk-Access Mac Messages / email 2FA) in one command:

```bash
uvx faster-mac-use setup --antigravity --with-autofill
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

### Wait for a value or require a condition

In CLI or MCP `code`, use a **read-only** page expression with `tab.waitForValue`. FMU polls while it returns JavaScript `undefined` and returns the first JSON value, including `0`, `false`, `""` or `null`. A timeout raises an error. Never put a click, submission or other write inside the expression.

```python
# After one Review click on the orders fixture, read its status as soon as it appears.
status = tab.waitForValue("document.querySelector('p')?.textContent || undefined", 5000)
print(status)
```

Use `tab.requireWait("Ready", 5000).click("Continue")` to stop on timeout, interrupted navigation or cancellation. For JavaScript, pass one read-only predicate with `tab.requireWait(js="window.ready", timeoutMs=5000)`. The condition resolves before the next action, including host operations. Earlier actions remain in effect. Ordinary `waitFor` and `waitForEval` are best effort.

In structured CLI or MCP web `steps`, use `{"waitFor":{"text":"Ready","required":true}}`. The client checks the daemon before sending these steps. Inside `code`, use the dedicated methods above. Older interpreters can ignore flags embedded in code. Update the daemon and Chrome extension when idle before using guarded macros. Keep their steps literal and in one document, without nested tools or arguments. Check the page before retrying any uncertain action.

For a long wait hidden in a saved macro or bound method, allow time for the entire request. For example, use `fmu repl --timeout 90 't.callTool("checked").diff()'` for a macro with a 60-second wait. In JSON CLI requests or MCP `cua` arguments, put `"timeout": 90` alongside `code` or `steps`. This extends the automatic response window in **seconds** (up to 180), leaving the page's `timeoutMs` unchanged. FMU rejects a guard that cannot fit in the remaining time with five seconds for the reply. A literal guarded macro is checked before its first action. Check for earlier effects before splitting a long request.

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

## Benchmarks

FMU ran live across five workloads. The Codex, Playwright MCP, stacked MCP and pixel columns use protocol simulations. The [full results](benchmarks/results/latest_benchmark.md) also include live agent-browser and open-computer-use runs. Raw JSON, per-turn traces, and the runner live in [`benchmarks/`](https://github.com/lifan-builds/faster-mac-use/tree/main/benchmarks) and the [benchmark report](https://github.com/lifan-builds/faster-mac-use/blob/main/docs/architecture_and_benchmarks.md); rerun them locally with `PYTHONPATH=src python3 benchmarks/run_benchmarks.py` or inspect every turn in the [interactive benchmark explorer](https://clifan.com/faster-mac-use/).

On the 10-operation web fixture, the live agent-browser run used 23,288 cumulative input tokens in 1,608 ms. FMU used 5,161 in 281 ms with DOM diffs. Both recorded zero cursor movement and zero focus changes in that test.

| Workload | FMU live · tokens / engine time | Codex CUA reference | Playwright MCP or stacked MCPs | Pixel CUA |
| --- | --- | --- | --- | --- |
| A. Web console (10 operations) | **3,382 / 104 ms** WebMCP · **5,161 / 281 ms** DOM diff | 7,390 / 559 ms | 231,305 / 1,850 ms | 83,215 / 3,400 ms |
| B. Calculator (11 operations) | **3,358 / 359 ms** | 1,502 / 509 ms | — | — |
| C. Web and native (14 operations) | **5,422 / 424 ms** | 2,736 / 683 ms | 129,010 / 3,200 ms | — |
| D. Three agents (25 operations) | **3,590 / 626 ms** | 20,192 / 1,842 ms | 293,950 / 4,850 ms | 430,800 / 7,600 ms |
| E. Triage with OCR (30 operations) | **9,708 / 841 ms** | 8,910 / 1,420 ms | 400,725 / 6,100 ms | 620,535 / 9,200 ms |

During benchmark runs, [`BackgroundIntrusionGuard`](https://github.com/lifan-builds/faster-mac-use/blob/main/benchmarks/guard.py) polls CoreGraphics cursor coordinates and `lsappinfo front` at 50 Hz and verifies `0.0 px` of cursor movement and `0` focus changes.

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

Instead of reinventing adapters for popular public and signed-SPA websites (`bilibili`, `xiaohongshu`, `twitter`, `reddit`, `v2ex`, `linux-do`, `1point3acres`, `hackernews`, etc.), `fmu opencli` (and `cua.opencli(...)` inside the REPL) runs all **1,291 commands across 171+ [`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI) adapters** (Apache-2.0) directly through FMU's existing MV3 Chrome extension via a temporary [local CDP relay](src/fmu/cdp_relay.py) using `OPENCLI_CDP_ENDPOINT`.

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
- **Stateful Python/JS REPL, 2026 W3C WebMCP & context compaction ([`cua_runtime.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/cua_runtime.py), [`browser_runtime_js.py`](https://github.com/lifan-builds/faster-mac-use/blob/main/src/fmu/browser_runtime_js.py))**: Exposes a single `cua` MCP tool (1,315 schema tokens in this run) supporting stateful REPL scripts (`cua.createBrowserTab`, `cua.getTab`, `cua.getApp`, `cua.fetch`, `cua.runSite`, `cua.opencli`), declarative `steps` batches, 2026 W3C WebMCP (`document.modelContext` / `navigator.modelContext`, Chrome `navigator.modelContextTesting`, declarative `<form toolname>`, and `window.__fmu.listWebMcpTools()`), reusable per-domain Virtual WebMCP macros (`~/.fmu/macros/`), concurrent swarms (`{"parallel": [...]}`), and 18-token tombstones that mask superseded snapshots so long runs stay linear in tokens.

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

Install `fmu` permanently with `uv`, `pip`, or Homebrew (first native run compiles the `fmu-ax` helper automatically):

```bash
uv tool install faster-mac-use      # or: pip install faster-mac-use
# From source: git clone https://github.com/lifan-builds/faster-mac-use.git && cd faster-mac-use && pip install -e .
```

Once installed globally, you can run `fmu setup --antigravity --use-installed-bin` or invoke `fmu` directly from the shell.

Run `fmu update --check` to check for a release. Run `fmu update` to upgrade and refresh your installed skills, plugins and Chrome bridge. Add `--no-setup` to update the package only. The CLI and MCP show hints from the last successful check. Set `FMU_NO_UPDATE_CHECK=1` to silence them. Claude Code users can also subscribe via the bundled native marketplace (`.claude-plugin/marketplace.json`).

### Chrome extension updates

After an update, reload **Faster Mac Use — Agent Bridge** in `chrome://extensions`. For local file uploads, enable **Allow access to file URLs** in the extension's details.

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
- Driving logged-in Chrome tabs without `DevToolsActivePort` modals uses the bundled unpacked MV3 extension (`~/.fmu/extension`); headless mode works without the extension.

```bash
python3 tests/test_fmu.py
python3 tests/test_headlessify.py
python3 tests/test_opencli_relay.py
PYTHONPATH=src python3 benchmarks/run_benchmarks.py
python3 benchmarks/run_captcha_benchmark.py --repeat 3 --strict
```

## Community

Thanks to the [LINUX DO](https://linux.do) open-source developer community for discussions and feedback.

## License

Running `fmu` locally as a CLI or MCP server [does not by itself apply the AGPL to your proprietary repositories](https://www.gnu.org/licenses/agpl-3.0.html#section2).

Open source under [AGPL-3.0-only](https://github.com/lifan-builds/faster-mac-use/blob/main/LICENSE), with the Section 7 attribution terms in [ATTRIBUTION.md](https://github.com/lifan-builds/faster-mac-use/blob/main/ATTRIBUTION.md), summary notices in [NOTICE](https://github.com/lifan-builds/faster-mac-use/blob/main/NOTICE), and trademark rules in [TRADEMARKS.md](https://github.com/lifan-builds/faster-mac-use/blob/main/TRADEMARKS.md). Under AGPL-3.0 Section 13, anyone modifying or hosting this software for remote network interaction (including Remote MCP endpoints or cloud browser services) must prominently offer users the Complete Corresponding Source under `AGPL-3.0-only`. Top-level agent skills (`skills/**`, `src/fmu/bundle/skills/browser-routing/`, `.agents/skills/browser-routing/`), the thin `npx` launcher (`npm/faster-mac-use/`), and community site adapters (`sites/*.yaml`) are separately licensed under **`MIT`** and **exempt from `CLA.md`**. Copies and modified versions must keep this credit in their README and `--version`, About, or MCP `serverInfo` output, mark their changes, and may not use the `Faster Mac Use`, `faster-mac-use`, `fmu`, or `lifan-builds` marks without written permission:

> Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)

Copyright © 2026 [lifan-builds](https://github.com/lifan-builds). Pull requests are welcome under [CONTRIBUTING.md](https://github.com/lifan-builds/faster-mac-use/blob/main/CONTRIBUTING.md) with a one-time [CLA](https://github.com/lifan-builds/faster-mac-use/blob/main/CLA.md). For licensing outside AGPL, open an issue.

<!-- mcp-name: io.github.lifan-builds/faster-mac-use -->

### Windows Live View

Windows has a native, opt-in non-activating preview panel. Use `cua.liveView(true)` or `{"liveView": true}` through MCP, or `fmu --live-view on`; use `false` / `off` to hide it. It shows browser/native previews, the current agent and operation, and a virtual cursor. Stop/Resume, zoom, a draggable header, tray controls, session management and native-target highlighting are provided. Hide preserves automation; Quit closes the UI and runtime. `dumpUiSnapshots` exports status and available images.

It does not restore minimized targets or fall back to foreground input. Capture limitations are explicit. Visible acceptance runs only on the dedicated CI desktop. See [Windows UI coverage](docs/windows-ui-parity.md).

`liveView` reports the saved preference; `visible` reports the helper's last observed state and may lag a toggle until its next approximately 200ms refresh. Hiding keeps the tray helper available; Quit exits it and the runtime. Cold-start failures include a boot log path and stderr summary. Full tracebacks are retained in `daemon-boot/` beside the runtime discovery path (`%LOCALAPPDATA%\fmu\daemon-boot\` by default on Windows).
