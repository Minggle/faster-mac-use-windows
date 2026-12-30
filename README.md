<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/wordmark-light.svg">
  <img alt="Faster Mac Use — FMU × Site2CLI × Agent Autofill" src="docs/assets/wordmark-light.svg" width="320">
</picture>

[![PyPI](https://img.shields.io/pypi/v/faster-mac-use?style=flat-square&label=PyPI&labelColor=101c26&color=095c49)](https://pypi.org/project/faster-mac-use/) [![GitHub Stars](https://img.shields.io/github/stars/lifan-builds/faster-mac-use?style=flat-square&label=Stars&labelColor=101c26&color=0b6bcb)](https://github.com/lifan-builds/faster-mac-use/stargazers) ![macOS Python 3.10+](https://img.shields.io/badge/macOS-Python%203.10%2B-1e293b?style=flat-square&labelColor=101c26) &nbsp;·&nbsp; [中文文档 (README_CN.md)](README_CN.md) · [Live Playground](https://clifan.com/faster-mac-use/)

**Background-first macOS computer-use engine (`FMU × Site2CLI × Agent Autofill`)** — drive signed-in Chrome and native Mac apps with **0.0 px cursor drift**, compile repeated sites into **zero-tab CLIs**, and autofill forms with **zero secrets in the prompt**.

> **Windows port preview:** this fork adds a native Windows backend alongside macOS, including opt-in Live View and tray controls. Install from this checkout using the Windows section below; the PyPI commands in the upstream quickstart do not install this fork. See the [design](docs/windows-port-design.md), [UI parity](docs/windows-ui-parity.md), and [validation report](docs/windows-validation.md) for exact versions and platform boundaries.

```sh
npx skills add lifan-builds/faster-mac-use   # 4 MIT agent skills (Claude Code, Cursor, Codex, OpenClaw)
uvx faster-mac-use mcp                       # stdio MCP server (or: brew install lifan-builds/tap/fmu)
fmu site install --pack starter              # 16 offline site CLIs; also try: fmu opencli hackernews top --limit 5
```

> **Copy prompt for any coding agent:** `Install faster-mac-use (npx skills add lifan-builds/faster-mac-use and uvx faster-mac-use mcp), verify with fmu doctor, and use fmu for background Chrome, zero-tab site CLIs, and native Mac apps.`

[![1×-speed Mac split-screen: coding on the left while fmu drives signed-in Chrome and Calculator in the background with 0.0 px cursor drift](docs/assets/fmu-background.webp)](https://clifan.com/faster-mac-use/)

## Architecture: FMU × Site2CLI × Agent Autofill

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
  <img alt="FMU × Site2CLI × Agent Autofill 3-Stage Local macOS Pipeline" src="docs/assets/architecture-light.svg" width="100%">
</picture>

## <a id="compare-tools"></a><a id="benchmarks"></a>Before vs. After

| Before (Traditional Browser / Stacked MCPs) | After (`FMU × Site2CLI × Autofill`) |
| --- | --- |
| Steals window focus, moves physical pointer, pops Chrome 144 remote-debugging modals (`Playwright MCP`, `chrome-devtools-mcp`) | **0.0 px** cursor drift, **0** focus steals, **0** Chrome 144 popups across 5 live workloads (50 Hz [`BackgroundIntrusionGuard`](benchmarks/guard.py)) |
| **231,305 tok** / **1,850 ms** (`Playwright MCP`) or **23,288 tok** / **1,608 ms** (`agent-browser` live) on 10-step web console | **5,161 tok** / **281 ms** DOM diff or **3,382 tok** / **104 ms** WebMCP (**78%–98% fewer tokens**; 404.3 avg tok/call over 23,186 field calls) |
| Re-opens browser tabs and dumps full ARIA trees on every repeated site read | **0 tabs** at **300.2 ms p50** (`fmu site` HTTP, ~8 tok payload) + **171+ adapters** over one MV3 extension (`fmu opencli`) |
| **293,950 tok** / **4,850 ms** in 25 sequential turns; single OS cursor collides across parallel agents | **3,590 tok** / **626 ms** in 2 turns with 3 parallel virtual cursors across Chrome + macOS AX |
| 5–7 turns scraping `<input>` attributes and pasting raw credentials into LLM context | **1-turn** `tab.prepareAutofill()` `@uid` map + OS Keychain vault ([`agent-autofill`](https://github.com/lifan-builds/agent-autofill)) + zero-FDA SMS/email 2FA |
| Uninspectable agent black box ([full 5-workload table](benchmarks/results/latest_benchmark.md)) | [![Zero-tab CLI demo](docs/assets/fmu-zero-tab-cli.webp)](docs/background-demo.md) · [`fmu replay` SVG trace](docs/assets/replay-demo.svg) |

*Measurements: live FMU & `agent-browser` runs + protocol-exact references (`o200k_base`, Dec 13, 2026); 7-day field sample (`fmu --perf 7`, 23,186 calls): **84.5 ms** headless, **137.8 ms** native AX, **300.2 ms** HTTP site, **375.0 ms** zero-tab MV3 fetch, **540.0 ms** live Chrome, **77.5%** diff/unchanged. Details: [Route matrix](docs/routes.md) · [Background demo](docs/background-demo.md) · [Architecture & benchmarks](docs/architecture_and_benchmarks.md) · [FMU vs Cua Driver](benchmarks/paired/README.md) · [v1.0.2 Changelog](CHANGELOG.md#102-2026-12-16).*

<details>
<summary><strong>Connect an agent &amp; permissions</strong> (Claude Code, Codex, Cursor, Antigravity, DeepSeek Harness)</summary>

Install globally with `uv tool install faster-mac-use` or `brew install lifan-builds/tap/fmu` (Homebrew 7: review the [formula](https://github.com/lifan-builds/homebrew-tap/blob/main/Formula/faster-mac-use.rb) and run `brew trust --formula lifan-builds/tap/faster-mac-use`). Upgrade anytime with `fmu update` (`fmu update --check` to check).

| Client | Setup |
| --- | --- |
| Claude Code | `claude mcp add faster-mac-use -- uvx faster-mac-use mcp` (or `.claude-plugin/marketplace.json`) |
| Codex | `codex mcp add faster-mac-use -- uvx faster-mac-use mcp` |
| Cursor / Windsurf / stdio MCP | Merge `{"mcpServers":{"faster-mac-use":{"command":"uvx","args":["faster-mac-use","mcp"]}}}` |
| Antigravity | `uvx faster-mac-use setup --antigravity` (add `--with-autofill` for [Agent Autofill](https://github.com/lifan-builds/agent-autofill)) |
| DeepSeek Harness / All | `uvx faster-mac-use setup --dsh` or `uvx faster-mac-use setup --all` (preview with `--dry-run`) |

**First run & permissions (`fmu onboard` / `fmu onboard --web`):**
- **Public web & signed-in Chrome** need neither Accessibility nor Screen Recording (`fmu doctor --task web`). For signed-in Chrome, run `fmu extension install`, enable **Developer mode** in `chrome://extensions`, and **Load unpacked** from `~/.fmu/extension` (`fmu doctor --task chrome`).
- **Native macOS apps** need Accessibility + Xcode CLT (`fmu doctor --task native --fix --only ax --wait`); **window capture & pixel OCR** request Screen Recording separately (`fmu doctor --task capture --fix --only capture --wait`). Inspect/clean agent tabs with `fmu tabs status` and `fmu tabs cleanup --dry-run`.

</details>

<details>
<summary><strong>CLI recipes, Site2CLI, 171+ OpenCLI adapters, Autofill &amp; CAPTCHA</strong></summary>

```sh
fmu opencli hackernews top --limit 5                                  # 171+ OpenCLI sites over FMU's existing MV3 extension
fmu learn https://linux.do/latest.json && fmu site linux-do latest    # compile endpoint -> 0-tab CLI; repair with: fmu site heal
fmu bench hn-algolia front_page                                       # benchmark learned adapter latency & tokens
fmu open https://example.com && fmu snapshot -i && fmu click @u2      # headless shell flow (~2 ms unchanged fmu diff)
fmu app Calculator click 7 Multiply 6 Equals                          # background native macOS AX
export FMU_TRACE=~/run.jsonl && fmu replay ~/run.jsonl -o run.svg     # record & render HTML / animated SVG replay
```

- **Site2CLI (`fmu site` / `fmu site mcp`)**: Read-only adapters use T1 direct HTTP, T2 zero-tab Chrome MV3 Service Worker fetch, or T3 in-tab fetch; writes require explicit confirmation. Starter adapters live in [`sites/`](sites/) and MIT routing skills in [`skills/`](skills/) (including [`browser-routing`](.agents/skills/browser-routing/SKILL.md)).
- **1-Turn Autofill (`--with-autofill`)**: `tab.prepareAutofill(purpose)` returns value-free `@uid` descriptors, OTP handoffs, and submit-button gates; `tab.applyAutofill(matchedRows, approvedValues)` fills matched controls and refuses to click submit before confirmation.
- **Guards & waits**: Use read-only `tab.waitForValue(expr, ms)` or fail-fast `tab.requireWait("Ready", 5000)` (`{"waitFor":{"text":"Ready","required":true}}` in `steps`; extend request window with `"timeout": 90` / `fmu repl --timeout 90`).
- **Autonomous CAPTCHA & same-tab handoff**: Inside `waitFor` / `tab.solveCaptcha(120000)`, FMU soft-solves checkbox Turnstile/reCAPTCHA/hCaptcha via trusted CDP click -> optional solver service (`fmu setup --captcha-solver capsolver`) -> optional free local YOLO vision (`fmu setup --captcha-vision`) -> agent-vision `tab.captchaTiles([...])` -> same-tab human handoff (`captchaHandoffTimeoutMs`).

</details>

<details>
<summary><strong>How it works, multi-agent isolation, platform scope &amp; tests</strong></summary>

- **Logged-in Chrome ([`browser_engine.py`](src/fmu/browser_engine.py), [`extension/background.js`](extension/background.js))**: Outbound MV3 bridge (`ws://127.0.0.1:19222/ext`) drives unfocused tabs in per-session `"Agent"` tab groups with CDP Focus Emulation, cross-origin iframe input, clipboard-safe `contenteditable` editing, and `DOM.setFileInputFiles` uploads.
- **Native macOS AX & Vision OCR ([`fmu_ax.swift`](src/fmu/native/fmu_ax.swift), [`mac_engine.py`](src/fmu/mac_engine.py))**: Warm universal2 Swift daemon (`/tmp/fmu-ax.sock`) with `AXObserver` dirty-subtree tracking (`<1 ms` diffs) and Apple Silicon `Vision.framework` OCR (`@ocr1..@ocrN` at zero vision tokens), plus optional Live View PiP (`fmu --live-view on|off`).
- **Stateful REPL & W3C WebMCP ([`cua_runtime.py`](src/fmu/cua_runtime.py), [`browser_runtime_js.py`](src/fmu/browser_runtime_js.py))**: Single `cua` MCP tool (1,315 schema tok) with `{"parallel": [...]}`, W3C WebMCP (`navigator.modelContext`, `<form toolname>`), reusable `~/.fmu/macros/`, 18-token stale-snapshot tombstones, and `LOCAL_PEERPID` multi-agent tab isolation (`cua.closeMyTabs()` never closes user tabs unless `force=True`).
- **Platform scope**: Native `fmu-ax` and `Vision.framework` OCR require macOS (Apple Silicon / macOS 14+ recommended) with Accessibility permission; signed-in Chrome needs the bundled MV3 extension (`~/.fmu/extension`), while headless mode works without it.

```sh
python3 tests/test_fmu.py && python3 tests/test_headlessify.py && python3 tests/test_opencli_relay.py
PYTHONPATH=src python3 benchmarks/run_benchmarks.py
python3 benchmarks/run_captcha_benchmark.py --repeat 3 --strict
```

</details>

<details>
<summary><strong>Windows development build &amp; Live View</strong> (PowerShell)</summary>

Use an interactive Windows desktop with Python 3.11 and [uv](https://docs.astral.sh/uv/). From this checkout on `fork-main` (or `main`):

```powershell
uv venv --python 3.11
uv pip install -e .
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\fmu.exe --version
'{"code":"let tab = await cua.createBrowserTab(\"headless\", \"https://example.com\"); return await tab.snapshot();"}' | .\.venv\Scripts\fmu.exe
```

Windows dependencies (`comtypes`, Pillow and WinRT OCR packages) install automatically through platform markers. No Swift or MSVC compilation is required. Run `.\.venv\Scripts\fmu.exe setup --antigravity` on Windows; prefer JSON on stdin in PowerShell.

To reuse a logged-in Chrome or Edge session, enable Developer mode at `chrome://extensions` or `edge://extensions` and load this checkout's `extension/` directory as an unpacked extension, then verify with `'{"code":"return await cua.getBridgeStatus();"}' | .\.venv\Scripts\fmu.exe`.

Native Windows actions use UI Automation patterns and explicitly supported background Win32 control messages (unsupported custom controls raise `UnsupportedBackgroundControlError` without falling back to global keyboard/mouse injection). Windows also provides an opt-in non-activating Live View preview panel (`cua.liveView(true)` / `fmu --live-view on|off`) with tray controls and target highlighting. See [design and boundaries](docs/windows-port-design.md), [Windows UI coverage](docs/windows-ui-parity.md), and [validation report](docs/windows-validation.md).

Cold-start failures include a boot log path and stderr summary; full tracebacks are retained in `daemon-boot/` beside the runtime discovery path (`%LOCALAPPDATA%\fmu\daemon-boot\` by default on Windows).

</details>

## License & Community

Running `fmu` locally as a CLI or MCP server [does not apply AGPL to your proprietary code](https://www.gnu.org/licenses/agpl-3.0.html#section2). Core engine and extension are licensed under [AGPL-3.0-only](LICENSE) with Section 7 attribution ([ATTRIBUTION.md](ATTRIBUTION.md)), [NOTICE](NOTICE), and [TRADEMARKS.md](TRADEMARKS.md). Top-level [`skills/`](skills/), [`sites/*.yaml`](sites/), and the [`npx` launcher](npm/faster-mac-use/) are **MIT** and exempt from [CLA.md](CLA.md). Copies and modified versions must retain: `Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)`.

Thanks to the [LINUX DO](https://linux.do) developer community. Contributions welcome via [CONTRIBUTING.md](CONTRIBUTING.md).

<!-- mcp-name: io.github.lifan-builds/faster-mac-use -->
