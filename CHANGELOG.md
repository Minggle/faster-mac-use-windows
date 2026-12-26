# Changelog

## 1.0.3 (2026-12-24)

### Local-first issue reporting (`report_issue`)

- Added an isolated top-level `report_issue` MCP tool alongside `cua` (`readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true`) and CLI parity via `fmu report-issue ... --json` with zero cloud phone-home.
- Enforced a 16 KiB payload boundary and a fail-fast Single Boundary Sanitizer that hard-rejects private keys, credentialed DB/Redis/HTTP URIs, Bearer/Cookie headers, API keys/PATs/JWTs, emails, SSNs, 13–19 digit card/account numbers, phone numbers, and raw home paths without echoing secrets.
- Added read-only auto-redacted OS/version/doctor diagnostics (`~/`) and structural two-step confirmation: `confirmedByUser: false` returns a sanitized `draft_ready` payload and `<=6000`-char prefilled GitHub issue URL (with markdown fallback); `confirmedByUser: true` submits via authenticated local `gh issue create` or returns `manual_submission_required` with the prefilled URL.
- Updated all four public skills (`skills/*`) and the bundled `browser-routing` skill with user-confirmation and zero-secrets/PII reporting guidance.

### Form target binding, annotations & batch execution

- Chrome form actions check the selected profile, tab and live document origin, cache document-scoped value-free form fingerprints in `prepareAutofill`, redeem site-bound Agent Autofill handles over `broker.sock` inside the MV3 document boundary, and stop remaining actions on field failure.
- Added click-through app and browser annotations (`annotate`, `clearAnnotations`), numbered `guide` callouts, and non-executing `dryRun` previews.
- Unified batch execution with execution speed tiers, modal replanning (`abortOnModal`), inline `observe`/`expect` verification, and native window streaming for region OCR and visual-change/visual-quiet waits.

## 1.0.2 (2026-12-16)

### First run on macOS

- Choose a task with `fmu onboard` or open the light/dark `/setup` workbench on loopback with `fmu onboard --web`. Run `fmu doctor --task web` for a prompt-free check, or replace `web` with `chrome`, `native` or `capture`. Public web and signed-in Chrome need neither Accessibility nor Screen Recording.
- Request Accessibility for native controls or opt into Screen Recording for window capture, Vision OCR and Live View. Use the setup page or `fmu doctor --task native --fix --only ax --wait` and `fmu doctor --task capture --fix --only capture --wait` separately. The helper can request access without a forced restart. Diagnostics identify the host app and guide you to the relevant macOS settings.

### Native windows and OCR

- When Accessibility exposes only window controls or misses the content, a named click can recover a unique label using fresh Vision OCR of that exact window. FMU rechecks the live target before clicking and gives a handoff hint if it cannot safely resolve the label. OCR handles CJK text and keeps windows separate.
- An immutable `SnapshotToken` binds Accessibility nodes, captured pixels and OCR references to one window, frame and generation. FMU rejects stale references and ambiguous matches, restores label references, verifies iPhone Mirroring targets and preserves published snapshots on Stop. Private recovery captures leave existing references intact.

### Chrome tab ownership and cleanup

- The v2 ledger in `~/.fmu/state/agent-tabs.json` keys tabs by Chrome profile and tab ID. It records owner PID and start time, session, opener, origin and last use. Claims survive extension reloads and daemon restarts. Disconnecting a profile preserves its records.
- Popups inherit ownership from FMU-opened tabs. Close and session-binding operations check claims or matching ledger evidence. Moving a personal tab into an agent group does not grant ownership. New sessions avoid group name collisions and idle sessions retire their old claims.
- Cleanup defaults to 30 minutes of inactivity, 120 seconds after detecting a dead owner or 30 seconds after an MCP session ends. It skips active, pinned, audible and protected tabs, unsaved forms and ordinary user interactions. Set `FMU_TAB_IDLE_TTL_MIN` to change the idle timeout.
- CAPTCHA holds expire after 45 minutes by default (`FMU_TAB_KEEP_TTL_MIN`) or on confirmed owner death after the grace period. A user interaction during handoff has extra protection. Releasing it requires both owner death and expiry, plus the grace period after the later event.
- Inspect with `fmu tabs status --json` or the summary in `getBridgeStatus()`. Preview with `fmu tabs cleanup --dry-run`, optionally adding `--orphans-only` or `--idle-minutes N`.

### Updates, integrations and packaging

- `fmu update --check` checks PyPI explicitly. `fmu update` upgrades and refreshes installed integrations. Add `--no-setup` for the package alone. Ordinary CLI and MCP calls use cached hints. Daemon compatibility now uses the package version, and native helper checks use file size and modification time. Fast daemon replies no longer fail on a closed socket during shutdown.
- The repository includes four MIT [skills](skills/), ten [starter site adapters](sites/), a thin [npm launcher](npm/faster-mac-use/) and [real-time macOS demos](docs/background-demo.md). Agent Autofill Core handoffs explain how to discover and call tools through `autofill_tools`. Interactive terminals can show a one-time star hint.
- Offline tests isolate the home directory, sockets, logs, tab ledger and bridge port. Browser fixtures skip the menu-bar worker. The intrusion guard now lives in the benchmark suite.
- `scripts/bump_version.py` aligns ten manifests. The PyPI workflow verifies the published source archive and pins the Homebrew formula to its SHA-256.

## 1.0.1 (2026-12-13)

- Include PyYAML in the default install so the CLI and daemon can read YAML site adapters and explicit `--adapter` files.
- Find installed YAML, YML and JSON adapters by domain or slug even when the `site` field is missing. Resolve relative adapter paths from the caller's working directory.
- Run the Python and TypeScript MCP cookbook examples offline with the installed `faster-mac-use` executable.

## 1.0.0 (2026-12-13)

- Start the same CLI or stdio server through `fmu` and `faster-mac-use`, including `uvx faster-mac-use mcp`.
- Use `open`, `snapshot` / `snap`, `click`, `fill`, `diff`, `close` and `app … click` alongside existing JSON requests.
- Check local components with `doctor`. Load the Chrome extension from a stable folder with `extension install`.
- Add MCP tool annotations and bilingual setup instructions with a measured background replay.

## 0.9.4 (2026-12-12)

### Fixed
- Reject autofill requests when the supplied target origin conflicts with the live tab.
- Prevent side effects from `--help` and `--dry-run` and avoid replaying non-idempotent browser actions during navigation.
- Route shared browser bridge calls correctly and handle short-lived upload controls, waits, and fetch attribution.
- Target scrolling to the selected accessibility pane and distinguish full snapshots, OCR fallback text, and Chrome IDs.

## 0.9.3 (2026-12-09)

### Added
- **On-demand CDP extension management (`installExtension`, `reloadExtension`, `triggerExtensionAction`):** load unpacked extensions, reload extensions in place without restarting Chrome, and trigger extension actions directly via CDP.
- **Multi-profile MV3 bridge and deterministic Chrome profile pinning:** support multiple simultaneous Chrome profiles on `/ext` with a deterministic pinned default profile, explicit profile selection, and partial-reconnect guards.
- **Auto-mute audible background agent tabs:** background agent tabs are muted by default so automated sessions stay silent.
- **Perf report spike alerts:** deterministic error-rate, p95 latency, and CAPTCHA spike alerts added to telemetry performance reports.

### Fixed
- **Pre-nav download Save-As fix:** eliminate sticky Save As dialogs via pre-navigation Fetch streaming, OOPIF blob capture, and a prompt guard.
- **Upload-UID preservation across SPA unmounts:** track CDP upload `change` events on `window` across SPA unmounts and preserve multi-upload UIDs within a batch.
- **Direct-MV3 Playwright thread marshaling:** marshal Playwright browser and session checks onto the worker thread in direct-MV3 paths.

## 0.9.2 (2026-12-07)

### Improved
- **CLI daemon wait budget scales with explicit `range(...)` loops and `time.sleep(...)`:** multi-step polling scripts using `for ... in range(N)` or `time.sleep(...)` now scale their CLI wait budget up to 40x (capped at 155s) instead of timing out prematurely at the naive 4x/8x loop multiplier.
- **Browser-routing skill guidance for Safari and native WebViews:** documents `fullPage: true` for `AXWebArea` controls, `steps` with `target` labels, and `op: "set"` on `popupbutton` (`<select>`) controls.
- **OSS legal hardening and CI enforcement:** added `NOTICE`, `TRADEMARKS.md`, `Dockerfile`, MIT license boundary for the `browser-routing` skill (`LICENSE` + `license: MIT` frontmatter), `scripts/check_legal.py` in CI, CodeRabbit configuration, and the `verify-faster-mac-use` verification skill and feature map.

## 0.9.1 (2026-12-06)

Found by reviewing recent real agent sessions (JAL Mileage Bank enrollment, British Airways, EVA Air, Wego) rather than demo pages.

### Fixed
- **Submit clicks now solve the CAPTCHA first.** In the JAL session the agent filled each form and asked the user to tick reCAPTCHA, using only `click` and fixed `wait` steps, so FMU's solve pipeline never ran; one token also expired between the user's tick and the agent's Submit ("Please check the box"). A Submit/Sign-in/Continue/Confirm click (or a form submit button) on a page with an unsolved reCAPTCHA, hCaptcha or Turnstile now solves it in place first (checkbox click, local vision, then the agent-vision grid handoff), then clicks while the token is fresh. If it stays unsolved, FMU withholds the click with an explicit error instead of submitting blank. Opt out per click with `captchaSolve:false`. Verified live: a plain `click Submit` on a real-scored reCAPTCHA page solved via local vision and the server received the token.
- **Agent guidance no longer leads agents to hand CAPTCHAs back to the user.** When asked to use FMU's solver, the JAL session's agent replied that it could not solve reCAPTCHA with any tool. The browser-routing skill, the Antigravity plugin rule, the waitFor error and the `--perf` advice now state that FMU solves CAPTCHAs in the user's own browser on their behalf, list `solveCaptcha` → `captchaTiles` before involving the user, and drop the paid-solver pitch (the solver-service client stays available as an unused opt-in).
- The CLI keeps listening while a `click` runs the pre-submit solve.

## 0.9.0 (2026-12-06)

### Added
- **Agent-vision fallback for reCAPTCHA image grids.** When the checkbox click, the paid solver service and local vision have all failed, `solveCaptcha` (and an ordinary `waitFor` that escalates) stops before the human-handoff wait and hands the grid to the driving agent: the prompt, grid size and a ~400 px screenshot of the challenge (~300 image tokens) saved under `~/.fmu/captcha/`. The agent answers with `tab.captchaTiles([...])` / `{"op":"captchaTiles","tiles":[...]}`; FMU clicks the tiles with trusted input, verifies, and returns either `solved` (remaining steps run) or the next round's screenshot. Dynamic grids take `verify:false` to inspect replacement tiles, `captchaTiles([])` verifies or skips, and `reload:true` fetches a new grid. Opt out per step with `agentVision:false`. Tested live: multi-round handoff, dynamic replacements and verify work. On today's reputation-degraded profile Google still answered "Please try again" to rounds that were visibly correct, so as with local vision the pass rate depends on session reputation.

### Fixed
- **Ordinary `waitFor` never escalated a CAPTCHA to the solver service or local vision when the batch started with `open`** (the most common agent call). The extension runs those batches during navigation, and its result skipped the host-side solver continuation, so the batch ended silently after the checkbox grace window and dropped the remaining steps. Verified live: `open` + `waitFor` on a real reCAPTCHA page now resumes via local vision with a 1550-char token.
- **CapSolver reCAPTCHA tasks used the wrong type name** (`ReCaptchaV2TaskProxyless`; CapSolver documents `ReCaptchaV2TaskProxyLess`). Task names for all four providers were re-checked against their current docs (CapMonster uses `RecaptchaV2Task` / `TurnstileTask`).
- Solver-service tasks are no longer created for captcha types the providers dropped: none of CapSolver, 2Captcha, Anti-Captcha or CapMonster solve hCaptcha any more, CapSolver/CapMonster dropped FunCaptcha, and a Cloudflare challenge page needs `cf_clearance` rather than a widget token. The step reports `no configured solver supports <kind>` instead of spending a paid request.
- Restored the optional-dependency floors `tiktoken>=0.7.0` / `curl-cffi>=0.7.0`, which release version bumps since 0.7.1 had been rewriting along with the package version.
- Provider errors are surfaced verbatim (`clientKey is invalid`) instead of `HTTP Error 400`; `failed` task status stops polling immediately.

### Improved
- **Paid solver first when configured**: for reCAPTCHA the pipeline is now checkbox click → solver service → local vision → same-tab handoff, so a configured key takes the fast path and local vision stays the free fallback.
- Solver tasks carry the page parameters providers use to raise token acceptance: reCAPTCHA `data-s` and anchor `sa`, Turnstile `data-action` / `data-cdata`.
- `fmu setup --captcha-solver <provider>` prompts for the key (or reads stdin), validates it with the provider's `getBalance`, and saves `~/.fmu/captcha_solver.json` with 0600 permissions.
- First poll after 3s, then every 2s (was a flat 4s).
- Real-site benchmark: fixed its widget-ready wait (it used an ignored key), labels hard-blocked sites `site-blocked`, records whether a solver service / local vision was active, and writes a Markdown report.
- Local-vision round log rotates at 1 MB.

## 0.8.0 (2026-12-06)

Real-website CAPTCHA solving, measured with the new `benchmarks/run_captcha_realsite_benchmark.py` (public real-scored demo pages, production daemon + MV3 extension, real Chrome).

### Added
- **Free local reCAPTCHA image-grid solving** (`fmu setup --captcha-vision`). FMU reads the cross-origin challenge bframe through the extension (`recaptchaFrame` RPC) and clicks the tiles chosen by [vision-ai-recaptcha-solver](https://github.com/DannyLuna17/VisionAIRecaptchaSolver)'s YOLO models, which run unchanged in an isolated `~/.fmu/captcha-vision` venv worker. It slots into the autonomous pipeline after the checkbox click and before the optional paid solver service. No API key; FMU itself stays dependency-free.
- Real-site benchmark: 12 public reCAPTCHA / Turnstile / Cloudflare-challenge / hCaptcha pages, reporting solve rate, method mix, latency and agent-output tokens.

### Fixed
- **Turnstile clicks never fired**: Cloudflare renders the widget iframe inside a closed shadow root, so the click target was always null. The checkbox is now targeted from the light-DOM host geometry (picking the real 300px widget host among multiple response fields).
- **Cloudflare managed challenge ("Just a moment…" / "Performing security verification") not detected** when only the response field is in the light DOM; same for script-rendered Turnstile widgets without `.cf-turnstile[data-sitekey]`. New fixtures `turnstile_closed_shadow` and `cloudflare_interstitial_managed` (controlled corpus 31/31, 0 FP/FN).
- CLI no longer times out while the daemon is still solving: requests whose `waitFor`/`solveCaptcha` can escalate into the CAPTCHA pipeline get a 300s listening allowance.
- Tile/verify clicks skip the checkbox warm-up wander and use a shorter dwell.

### Results (real sites, 2 trials each)
- Turnstile / Cloudflare challenge: **10/10, median 4.9s** (all `checkbox-click`; was 2/6 before the closed-shadow fix).
- reCAPTCHA v2 image challenges: **5/10 via local vision** under a reputation-degraded profile after hours of repeated automated solves (8/10 on the first, fresh-reputation run; 0/10 before). reCAPTCHA scales the number of rounds with session reputation, so results depend heavily on profile/IP history.
- hCaptcha: 0/4 locally (no maintained local model); configure a solver service or use same-tab handoff.

## 0.7.3 (2026-12-06)

### Fixed — real-world detection accuracy (found by running FMU against live solver-vendor demo sites)
- **False positive: solver-vendor branding.** `img[src*='captcha']` matched logo/icon SVGs such as `twocaptcha-logo-*.svg`, so every page on sites like 2captcha.com false-detected a generic CAPTCHA widget and pinned handoff tabs. Image matches now skip `.svg` sources and logo/icon/brand/flag asset paths. Regression fixture `solver_vendor_branding` added.
- **False negative: lazy/unrendered Turnstile widgets.** Turnstile detection required the `challenges.cloudflare.com` iframe, but real widgets render on a delay — `.cf-turnstile[data-sitekey]` + script/response-field now suffice (matching the existing funcaptcha/friendly/mtcaptcha DOM fallbacks). The empty-placeholder negative control still passes because it has neither script nor response field.
- Generic captcha-control matching no longer fires on provider response fields (`g-recaptcha-response`, `h-captcha-response`, `cf-turnstile-response`) — those are evidence of a provider widget handled by provider detection.

## 0.7.2 (2026-12-06)

### Improved
- **Autonomy-first agent guidance for CAPTCHAs**: the browser-routing skill, the waitFor error message, and the captcha-handoff pin line now give agents an explicit escalation ladder — stay autonomous (retry `tab.solveCaptcha({timeoutMs:60000})`; solver-service tasks take 15-40s once configured) and involve the user only as the absolute last resort in the same pinned tab. Previously the failure-path messages read as "finish it visibly in the pinned tab", biasing agents toward premature human handoff.
- `captchaStatus().action` for unsolved widgets is now `solve_in_tab` (was `human_solve_in_tab`) — solving happens in this tab, autonomously preferred.

## 0.7.1 (2026-12-06)

### Improved
- **Humanized trusted CAPTCHA clicks**: checkbox clicks now use a curved Bezier approach with ease-in-out velocity, behavioral-warmth mouse wandering before the click, sub-pixel jitter, 300-700ms hover dwell, and press/release pixel drift — replacing the teleport click that real-world risk engines flag. Implemented inside the MV3 extension (`dispatchHumanizedClick` RPC) for real-Chrome sessions and in the CDP layer for Playwright/CDP sessions.
- **Adaptive escalation**: when the risk engine rejects a checkbox click and opens the image challenge, the grace window now cuts to the solver/handoff layers within ~1.5s instead of burning the full 8s.
- **Solve-rate benchmark harness** (`benchmarks/run_captcha_solve_benchmark.py`): measures real end-to-end soft-solve pass rate and latency on always-pass test keys (reCAPTCHA + hCaptcha) and real risk-scored demos — 3/3 hCaptcha @ 2.8s median, 3/3 reCAPTCHA test-key @ 6.8s median.
- Click errors in `solveCaptcha` now surface as `detail` instead of being swallowed.

### Notes
- Controlled-mechanism metrics only; hostile real-scored widgets remain reputation-gated. Opt-in solver services and the audio-challenge path (roadmap) cover the rejected-checkbox case.

## 0.7.0 (2026-12-06)

### Added
- **Autonomous in-page CAPTCHA solving, browser-use style**: ordinary `waitFor` in visible MV3/CDP Chrome now solves rendered checkbox-stage reCAPTCHA, hCaptcha, and Cloudflare Turnstile challenges autonomously where they stand — a trusted CDP click on the widget checkbox, in the same tab, with no agent branching — then resumes the original wait. Verified end-to-end in real Chrome against Google's official reCAPTCHA test keys: the wait detected the widget, clicked it, and resumed with `solved token length` and zero errors or human interaction.
- **Optional solver-service integration for hard challenges**: when a challenge does not clear within `captchaSolveGraceMs` (default 8000 ms) and a solver API key is configured, FMU extracts the sitekey in-page, submits a task to the user's own solver service (CapSolver, 2Captcha, Anti-Captcha, or CapMonster — anti-captcha `createTask`/`getTaskResult` API), injects the returned token into the same page, fires provider callbacks (`data-callback`, `___grecaptcha_cfg` clients), and resumes. Configure via `~/.fmu/captcha_solver.json` (`{"provider": "capsolver", "api_key": "..."}`) or env (`FMU_CAPTCHA_SOLVER` + provider key env / `FMU_CAPTCHA_API_KEY`; `FMU_CAPTCHA_SOLVER_HOST` overrides the API host for compatible/self-hosted endpoints).
- **Explicit `tab.solveCaptcha()` / `{op:"solveCaptcha"}` primitive**: runs the full pipeline on demand — trusted checkbox click, solver service when configured, then same-tab human handoff as the final fallback — and reports `solveCaptcha: solved via checkbox-click|solver-service|human-handoff in Nms`.
- **Graceful degradation unchanged**: no solver key or unsolvable challenge → the v0.6.0 same-tab human handoff wait still applies; `captchaSolve: false` per-step opts out of autonomous solving; headless sessions remain fast-fail by default and can use explicit `solveCaptcha` or request-level `defaultCaptchaHandoff`/`captchaSolverAvailable` overrides for controlled testbeds.

## 0.6.0 (2026-12-05)

### Added
- **Automatic same-tab CAPTCHA handoff/resume in visible Chrome**: ordinary `waitFor` in MV3/CDP-attached visible Chrome now pauses across detected CAPTCHAs instead of immediately failing, leaves the challenge untouched for up to `captchaHandoffTimeoutMs` (default 120000 ms), and resumes the original wait after visible completion. Use `captchaHandoff: false` for the prior fast-fail behavior. Headless sessions remain fast-fail by default and can opt in for controlled/self-clearing fixtures.
- **Benchmark coverage for automatic handoff**: the controlled CAPTCHA benchmark now measures and gates an auto-resume fixture alongside explicit `waitForCaptchaClear()` and ordinary headless fast-fail latency. Turnstile widgets participate in automatic handoff when it is enabled while preserving the prior non-interfering behavior for ordinary headless waits.

### Fixed
- **Visible-text wait correctness**: text waits no longer match JavaScript source when the page has no visible text.
- Verified the flow in real visible Chrome using Google's official reCAPTCHA test keys: detection, default automatic handoff waiting, opt-out fast-fail, same-tab completion, structured solved status, and continuation all passed.

## 0.5.18 (2026-12-05)

### Fixed & Optimized
- **CAPTCHA provider correctness and agent-token efficiency**: Friendly Captcha v2 `frc-captcha-response` completion is recognized, current DataDome `captcha-delivery.com` challenge frames are detected, and explicit `captchaStatus` calls no longer repeat the passive handoff instruction line. The controlled benchmark now covers 28 fixtures; positive full agent output dropped to a median of 122 tokens while strict accuracy, latency, and token budgets remain enforced in CI.

## 0.5.17 (2026-12-05)

### Added
- **CAPTCHA benchmark harness and wider detection coverage**: Added `benchmarks/run_captcha_benchmark.py` with a controlled 26-fixture corpus, accuracy/latency/token budgets, committed baseline results, CI enforcement, and research-backed live-testbed methodology. Detection now covers Friendly Captcha, MTCaptcha, DataDome, and AWS WAF in addition to the v0.5.16 providers.

### Fixed & Optimized
- **CAPTCHA false-positive and token reductions**: Unrendered provider placeholders, invisible reCAPTCHA, small badges, ordinary prose about CAPTCHAs, and large-DOM negative pages no longer trigger handoffs. The structured status payload was compacted from roughly 158 tokens for an unsolved reCAPTCHA fixture to about 80 tokens (negative statuses about 50), while preserving provider/stage/action/handoff metadata.

## 0.5.16 (2026-12-05)

### Added
- **CAPTCHA-aware same-tab human handoff**: Added provider-aware in-page detection for rendered reCAPTCHA, hCaptcha, Cloudflare challenge/Turnstile, FunCaptcha/Arkose, GeeTest, and CAPTCHA interstitials; strict-CSP-safe `tab.captchaStatus()` / declarative `captchaStatus` steps; `tab.waitForCaptchaClear()` / `waitForCaptchaClear` waits; automatic `captcha_handoff:*` tab pinning; and explicit no-click/no-refresh resume guidance. FMU intentionally does not bypass CAPTCHAs or inject third-party solver tokens.

### Removed
- **Experimental generic gate solver**: Removed the unused `gate_solver` / Autoconsent DPSM experiment while retaining its SPA upload fix; CAPTCHA handling now ships as a focused detection + same-session human-handoff primitive.

## 0.5.15 (2026-12-05)

### Added
- **Default-on background auto-update & version-stamped setup sync**: Added zero-latency detached background auto-updating (`src/fmu/update.py`, `src/fmu/cli.py`), automatic version-stamped skill/plugin setup sync on upgrade, and `fmu update` controls (`tests/test_update.py`).
- **Claude Code plugin marketplace manifest**: Added `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` for one-command Claude Code marketplace installation.
- **Gate detection, CMP dismissal, and DPSM solver**: Added `detectGate`, Autoconsent CMP dismissal, Agent Autofill DPSM solver (`src/fmu/gate_solver.py`), and SPA upload fixes (`tests/test_gate_solver.py`).

## 0.5.14 (2026-12-05)

### Added
- **Zero-extension OpenCLI CDP relay (`fmu opencli` / `cua.opencli`)**: Added an ephemeral loopback CDP WebSocket server (`src/fmu/cdp_relay.py`) wired to FMU's existing MV3 extension via opt-in `cdpSubscribe` / `cdpUnsubscribe` RPCs and `cdpEvent` forwarding (`extension/background.js`, `src/fmu/ext_bridge.py`, `src/fmu/cli.py`, `src/fmu/cua_runtime.py`). Unlocks 1,291 commands across 171+ `jackwener/OpenCLI` (Apache-2.0) adapters with zero second Chrome extension, zero OpenCLI daemon, `0` tabs for public commands, auto-closed background `"Agent"` tabs for authenticated/signed-SPA commands, and cached `~/.npm/_npx` binary reuse (`tests/test_opencli_relay.py`).
- **2026 W3C WebMCP runtime upgrade**: Updated `src/fmu/browser_runtime_js.py` to support `document.modelContext ?? navigator.modelContext`, Chrome `navigator.modelContextTesting` (`listTools` / `executeTool`), declarative HTML `<form toolname="..." tooldescription="...">` discovery and submission via `setNativeValue`/`requestSubmit`, and `window.__fmu.listWebMcpTools()`.
- **Safe tab lifecycle cleanup (`tabCleanup` / `reopenClosedTab`)**: Added configurable idle-tab parking/reaping (`off` | `park` | `safe-reap`) with menu-bar sweep/reopen controls (`src/fmu/prefs.py`, `src/fmu/browser_engine.py`, `extension/background.js`, `src/fmu/native/fmu_ax.swift`, `tests/test_tab_lifecycle.py`).
- **`fmu headlessify` & `fmu site` zero-tab fast paths**: Added warm daemon fast-path routing, pooled `curl_cffi` HTTP/2 transport, mtime-cached YAML adapters, HTML stripping, and T2 zero-tab Chrome MV3 service-worker `cua.fetch()` (`src/fmu/headlessify.py`, `tests/test_headlessify.py`).
- **Strict-CSP `waitForEval` / `waitForChange`, regex & CJK `waitFor`, and `TabHandle.reload()`**: Added `tab.waitForEval()`, `tab.waitForChange()` (with `wait_eval_csp` CDP escalation on strict-CSP hosts like Colab/GitHub/X/Discord), `/regex/flags` + Simplified/Traditional CJK matching, `failOn` early abort, and `tab.reload()` (`src/fmu/cua_runtime.py`, `src/fmu/browser_cdp.py`, `src/fmu/browser_runtime_js.py`, `extension/background.js`).

### Fixed & Optimized
- **Shadow DOM / iframe file uploads & HTTP stream fallback**: Pierced open Shadow DOM and same-origin iframes across all four MV3 upload handlers (`injectInlineFilesOnTab`, `setInputFilesOnTab` via `Runtime.evaluate` -> `DOM.requestNode`, `streamFilesViaHttpOnTab`, `uploadFileChunk`), added a 5s connect/header `AbortController` timeout with automatic chunked upload fallback on stream failure, and routed `fill()` on `<input type="file">` into upload escalation (`extension/background.js`, `src/fmu/ext_bridge.py`, `src/fmu/browser_runtime_js.py`, `src/fmu/browser_engine.py`).
- **Headlessify secret scrubbing, auto-learn filters, transient 429/5xx, and project attribution**: Broadened query-param scrubbing/auditing (`*csrf*`, `uin`, `payment_source_id`, `guild_id`, opaque base64 blobs, epoch cache-busters), rejected ephemeral `/_next/data/`, percent-encoded/long entity slugs, and oversized projections in auto-learning, gated background auto-learning by `min_hits=2` while skipping `TIER0_HINTS` CLI domains, separated transient `429`/`5xx`/`0` from `DRIFT_DETECTED` (respecting `Retry-After`), and excluded plugin/temp directories from project attribution (`src/fmu/headlessify.py`, `src/fmu/sessions.py`).
- **MV3 bridge speed, on-demand `Fetch.enable`, and large-eval compaction**: Parallelized and deduplicated `ensureDebuggerAndFocusEmulation` CDP init commands, switched `Fetch.enable` download interception to active agent action windows only, raised renderer liveness TTL to 20s and `Page.captureScreenshot`/fused `createBrowserTab` timeouts, added dead-end 404/422/5xx and unexpected login-redirect fast-fail with adaptive polling in `waitFor`, and added consecutive identical/append-only compaction for `>=1500`-char `eval` outputs in diff mode (`extension/background.js`, `src/fmu/browser_engine.py`, `src/fmu/browser_runtime_js.py`, `src/fmu/browser_session.py`, `src/fmu/ext_bridge.py`).
- **Native `fmu-ax` fast paths & 10ms diff regression fix**: Skipped AX tree walking/serialization on pure `screenshot` calls, fused `ocr` + `screenshot` into a single `ScreenCaptureKit` capture, pruned zero-size/offscreen/duplicate AX noise, and moved `ContinuityHIDSession`/`quartzWindowInfo` inside the `steps` branch to restore sub-5ms unchanged `AXObserver` diffs (`src/fmu/native/fmu_ax.swift`).

## 0.5.13 (2026-12-03)

### Added
- **Autofill setup & atomic form-metadata / OTP bridge (#294)**:
  - Added `fmu setup --with-autofill` to wire the companion `agent-autofill` broker and added an atomic form-metadata + OTP handoff bridge (`src/fmu/autofill_bridge.py`, `src/fmu/setup_cmd.py`, `src/fmu/cua_runtime.py`).
- **CDP Fetch POST/one-time attachment capture & chunked streaming downloads**:
  - Captured POST and one-time attachment responses via CDP Fetch and streamed large MV3 downloads in chunks over the WebSocket bridge (`extension/background.js`, `src/fmu/browser_engine.py`).
- **Offline/headless GitHub Actions CI workflow**:
  - Added macOS CI running offline/headless unit tests, MV3 syntax checks, Swift native helper build, and CLI/MCP smoke checks (`.github/workflows/ci.yml`).

### Fixed
- **Detached JS file inputs & >150MB streaming uploads (#303)**:
  - Made `tab.upload` and MV3/CDP upload plumbing fail loudly with an actionable error instead of silently falling back to an unrelated `input[type="file"]` when the target triggers a detached JS file input (e.g., Bilibili Studio subtitle modal).
  - Removed the base64 memory/IPC bottleneck and 150MB upload cap by routing direct CDP `DOM.setFileInputFiles` without eager base64 encoding when file URL access is enabled, adding a one-time loopback HTTP binary stream (`uploadFilesStream`) into Chromium `BlobStorage` when file URL access is disabled, and switching chunked fallback to `Blob`-backed accumulation (`src/fmu/browser_engine.py`, `extension/background.js`).
- **Multi-hop client-side redirect runtime initialization race (#300)**:
  - Retried `BrowserTabSession.ensure_runtime` across multi-hop navigation context destructions (`302` -> meta-refresh -> `location.replace` -> history) and expanded `_eval_batch_handling_navigation` slice headroom (`src/fmu/browser_engine.py`).
- **MV3 `beforeunload` bypass & silent download hardening**:
  - Bypassed `beforeunload` confirmation prompts during agent tab close/navigation and hardened silent agent download handling (`extension/background.js`).
- **Browser-routing skill & plugin polish**:
  - Raised cold `fmu` daemon readiness budget in the bundled `browser-routing` skill from 1.2s to 5.0s and slimmed the Antigravity plugin rule.

## 0.5.12 (2026-12-01)

### Fixed
- **MV3 bridge, CDP/iframe matching, macOS daemon, CLI/guard/sessions, & telemetry/replay hardening (#167–#171)**:
  - Keep tab claims in `chrome.storage.session` (with CSP state in `local`), serialize parallel `ensureAgentGroup` calls, prevent `waitForTabLoad` from resolving on stale pre-navigation URLs, and fence overlapping screencast/preview operations (`extension/background.js`).
  - Normalize CRLF and non-BMP/Unicode text in CDP key dispatch, enforce strict origin/name/index matching in iframe probing without unrelated fallbacks, and resolve relative iframe `src` URLs in the in-page runtime (`src/fmu/browser_engine.py`, `extension/background.js`).
  - Raise when both stop-file and RPC fail in `engage_stop`/`clear_stop`, replace inodes atomically when staging binaries, anchor/escape `pkill` patterns, serialize daemon startup with `flock`, and prefix-gate TCC retries so UI text never triggers unintended replays (`src/fmu/mac_engine.py`).
  - Account for dict-shorthand `waitFor` budgets before socket writes, sample final focus in `guard` for sub-100ms runs, and key session ownership by canonical repo path (`src/fmu/cli.py`, `benchmarks/guard.py`, `src/fmu/sessions.py`).
  - Redact quoted JSON secret keys in `sanitize_error`, split JSONL on LF only so U+2028/U+2029 stay intact, and deduplicate replay SVG/HTML chart rects to linear size (`src/fmu/telemetry.py`, `src/fmu/replay.py`).
- **iPhone Mirroring focus activation, ghost diff baseline, CJK OCR, & `AppHandle` parity**:
  - Stabilized iPhone Mirroring focus settling, routed continuity navigation chords (`Cmd+1`/`Cmd+2`/`Cmd+3`) via menu bar when available, and cleared existing text (`Cmd+A` + `Backspace`) on continuity `set` (`src/fmu/native/fmu_ax.swift`).
  - Enabled `automaticallyDetectsLanguage` on accurate macOS Vision OCR requests for CJK recognition and prevented ghost diff baselines when live OCR is present with empty AX nodes (`src/fmu/native/fmu_ax.swift`).
  - Added `AppHandle` REPL parity aliases (`tap`, `fill`, `type`, `key`, `press`, `ocrValue`, dict-arg `scroll`, and `@o` UID support in `set`) (`src/fmu/cua_runtime.py`).

## 0.5.11 (2026-12-01)

### Added
- **Cached update checks, `fmu update`, and MCP update hints**: Added non-blocking cached version checks, one-command `fmu update` (`--check`, `--json`, `--no-setup`), `--status` structured update metadata, and MCP `initialize` upgrade instructions.

### Fixed
- **iPhone Mirroring (`ContinuityHIDSession`) offscreen activation & stale overlay filtering**: Activated, unhid, and unminimized offscreen (`kCGWindowIsOnscreen == 0`) iPhone Mirroring windows before dispatching HID clicks, and filtered stale hidden `"iPhone in Use"` / `"Connect"` AX overlay nodes when live Vision OCR shows active iOS UI.
- **iPhone Mirroring keyboard Shift leak & `Cmd+V`**: Switched `ContinuityHIDSession` to a `.privateState` `CGEventSource` with explicit modifier `flagsChanged` press/release events (including device-dependent left-modifier masks) and explicit `flags = []` on unshifted keys, fixing Shift leaking across uppercase typing (e.g. `"Secret2"` -> `"SECRET@"`) and `Cmd+V` sending literal `'v'`.
- **Daemon child reaping, MCP JSON-RPC validation, `tiktoken`, and CDP `Shift+a`**: Replaced `proc._child_created = False` with background daemon reaper threads so spawned `fmu`/`fmu-ax` launchers never leak `<defunct>` zombies; hardened `serve_mcp` against non-dict JSON, `params: null`, non-dict `arguments`, and unknown tool names; switched `estimate_tokens` to `_ENC.encode_ordinary` so literal `<|endoftext|>` in page text never raises `ValueError`; and applied Shift uppercasing to single ASCII letters in `parseCdpKeySpec` / `_parse_cdp_key_spec`.

## 0.5.10 (2026-11-30)

- Fixed window selection for macOS screenshots and OCR when an app has multiple windows, including the live iPhone Mirroring window and its hidden setup window.

## 0.5.9 (2026-11-29)

### Added
- **One-command DeepSeek Harness (`dsh`) setup (`fmu setup --dsh`)**: Added `--dsh` (and `--all` auto-detection) to install `browser-routing` into `~/.agents/skills/` and idempotently register `faster-mac-use` in `~/.dsh/profiles/desktop/cordis.patch.yml` (stripping default standalone `[]` placeholders so YAML stays valid and hot-reloads without restarting `dsh`), alongside `"dsh": "DeepSeek"` session attribution (thanks `@Minggle`, #1).
- **Lazy `TabHandle`/`AppHandle` & fused `evalValue`/`textValue`**: Multi-statement REPL calls now defer handle initialization and fuse `createBrowserTab` + pending `waitFor`/`click`/`fill` steps + trailing `.eval(...)`/`.text(...)` into a single `evaluate_value` batch without intermediate DOM snapshots/diffs, while pipelining MV3 `createBrowserTab` + initial `executeBatch` in one WebSocket turn.
- **Chunked CDP file upload up to 150 MB & `fileAccess` bridge status**: When Chrome's `"Allow access to file URLs"` toggle is off and a file exceeds the single-message inline cap, `fmu` streams 2 MB chunks into `File` + `DataTransfer` over CDP (`uploadFileChunk`), and reports `fileAccess=true|false` in `cua.getBridgeStatus()`.
- **Silent Agent-tab download capture & 18-site live CUA benchmark**: Silently captures downloads triggered in Agent tabs (`~/.fmu/downloads` / `FMU_DOWNLOAD_DIR`) while suppressing Chrome's Save As modal and Download Bubble UI, and ships `benchmarks/run_live_cua_benchmark.py`.
- **`<nav>` / `<aside>` / sidebar folding & step aliases**: Folds heavy navigation/sidebar containers (`>= 12` links/buttons, including SPA `#d-sidebar` wrappers) beyond the first 8 items without starving `<main>`, accepts `text=` on `click`/`move`/`select`/`upload` and `js=`/`script=`/`expression=` on `eval`, and expands `waitFor` seconds normalization + in-page `waitForCondition` ceiling to `120s` (including 2-arg `waitFor(cond, {timeout})`).

### Fixed
- **Token & `<canvas>` OCR overhead**: Enforced `FMU_MAX_EVAL_CHARS` (`16,000` chars) by default in `evaluate_value`, skipped eager `canvas.toDataURL("image/png")` and auto-Vision OCR on standard DOM pages (`> 8` semantic controls) unless `ocr` is requested, excluded `"imagePath"` OCR calls from `app:ax` telemetry, and defaulted repeat `cua.getApp()` calls to `diff=True` (`<1 ms` `AXObserver` diffs).
- **Strict-CSP quoted arrow `eval`, Lit Shadow-DOM `.fill()`, & daemon/MV3 hardening**: Invoked returned functions (`typeof v === "function"`) on strict-CSP `eval` (`evalStepCodeOnTab` and `_eval_step_via_cdp`) with real `execMs` telemetry, synced custom-element shadow host `.value` with `composed: true` `input`/`change` events on `.fill()`, created background CDP targets (`Target.createTarget(background=True)`), bounded `executeBatch` eval timeouts, and hardened `serve_runtime_daemon` `flock` handoff on restart.

## 0.5.8 (2026-11-26)

### Added
- **Bundled `browser-routing` skill & native Antigravity plugin (`fmu setup`)**: Shipped the sanitized, public `browser-routing` skill in `.agents/skills/browser-routing/SKILL.md` and inside the PyPI wheel (`src/fmu/bundle/`), paired with a native Antigravity plugin (`plugin.json`, `mcp_config.json`, `rules/AGENTS.md`, `skills/browser-routing/SKILL.md`, `assets/logo.svg`). Run `uvx --from faster-mac-use fmu setup --antigravity` (or `--claude`, `--codex`, `--cursor`, `--skill-only`, `--all`) to install both `faster-mac-use` and `browser-routing` in one step so agents route straight to fast CLIs/APIs and background `fmu` tabs instead of slow built-in browser subagents.
- **Chinese README (`README_ZH.md`) & routing architecture diagram**: Added `README_ZH.md` linked from the top of `README.md` alongside `docs/assets/browser-routing-bundle.svg` and 7-day field telemetry (`8,460` live calls, `576` avg tokens, `49–145 ms` p50).
- **Playwright selector aliases in `resolveEl`**: Supported Playwright `:visible`, `:has-text(...)`, and `text=` selectors plus `css`/`id`/`label`/`locator` target aliases.

## 0.5.7 (2026-11-25)

### Added
- **MCP Registry manifest & Glama score badge**: Added `server.json` conforming to the official MCP Registry `2025-12-11` schema (`io.github.lifan-builds/faster-mac-use`), Glama B-rating score badge backlink, and `mcp-name` PyPI ownership tag in `README.md`.
- **Adversarial regression suite (`tests/test_adversarial_fixtures.py`)**: Added deterministic adversarial fixtures covering JS/meta/history client-side redirects, strict-CSP & Trusted Types pages, REPL nested quotes/comments/subscripts/augassign/dict comprehensions/imports/IIFEs, and sibling OOPIF & discarded/unloaded-tab edge cases.

### Fixed
- **REPL transpiler & sandbox edge cases**: Fixed `_rewrite_braces` corrupting Python dict/set comprehensions with tuple unpacking (`{k: v for k, v in pairs}`), updated `TabHandle.evalValue` to accept optional `options`/`maxChars` arguments when rewritten from `tab.eval(js, maxChars)`, and blocked bare `import urllib` in `_fmu_safe_import`.
- **Trusted Types strict-CSP escalation**: In-page `runInPageEval` and `executeBatch` now recognize Trusted Types `TypeError` (`TrustedScript`) alongside `EvalError`/`unsafe-eval` and cache the live page hostname in `_strict_csp_hosts`.
- **Sibling OOPIF ranking & unloaded-tab normalization**: `probeAndPrepIframeInTab` and `_probe_playwright_iframe` now exclude `readOnly` inputs from `isEditable`, rank exact href / `frameName` `score` ahead of stale sibling `hasFocus`, preserve explicit nested `frameIndex == -1` targeting, normalize `status: "unloaded"` tabs as `discarded: true` in `listTabs`, and expose `pendingUrl` in `getTabInfo`.

## 0.5.6 (2026-11-25)

### Added
- **Scoped agent tab cleanup & user-tab guard (`closeMyTabs`)**: Added `cua.closeMyTabs({keep, tabs})` / `{"closeMyTabs": ...}` to close only tabs opened by the calling session while keeping user-opened tabs untouched on `tab.close()` unless `force: true` is passed, consolidated `cua-*` parallel sub-agent Chrome tab groups, and preserved `agentTag` claims across process retirement for post-exit worker cleanup.
- **REPL statements, stdlib imports & nested-quote recovery**: `cua` REPL now executes top-level subscript and attribute assignments (`res["k"] = tab.eval(...)`, `obj.k = v`), augmented assignments (`+=`), `del`, `assert`, safe Python stdlib `import` / `from ... import ...` (`re`, `json`, `urllib.parse`, `datetime`, `math`, `collections`, etc.), comments before indented blocks, unquoted IIFEs, and unescaped nested quotes inside `.eval(...)`, and documents `listExtensions` / `setExtensionEnabled` in the MCP `cua` tool schema.

### Fixed
- **Live `TabHandle.url()` & `TabHandle.title()` across client-side redirects**: `TabHandle.url` / `TabHandle.url()` and `TabHandle.title` / `TabHandle.title()` now flush pending steps and query the live tab URL/title (`getTabInfo` over the MV3 extension bridge and live Playwright frame state) instead of returning stale cached `sess.last_url` after JS, meta-refresh, or affiliate interstitial redirects.
- **README quickstart & architecture pass**: Tightened above-the-fold hook, visual proof, one-command `uvx` / MCP setup, and architecture reference.

## 0.5.5 (2026-11-25)

### Added
- **Chrome extension listing & toggling (`management` permission)**: Added `"management"` permission in `extension/manifest.json`, `listExtensions` / `setExtensionEnabled` RPCs in `extension/background.js` (refusing to disable `chrome.runtime.id` itself so the MV3 bridge can never self-disconnect), `BrowserEngine.list_extensions()` / `BrowserEngine.set_extension_enabled()`, and `cua.listExtensions()` / `cua.setExtensionEnabled(id_or_name, enabled)` with safe unique name/ID lookup and top-level JSON/MCP request support (`{"listExtensions": ...}`, `{"setExtensionEnabled": ...}`).
- **REPL & telemetry ergonomics**: Support coordinate/dict arguments in `TabHandle.click()` / `moveCursor()`, normalize seconds timeouts (`timeout` / `timeout_s` / `timeoutSeconds`) in `waitFor()` and raw JSON steps, and seed `strictCsp` from `_strict_csp_hosts` on `executeBatch` while tagging cached `eval_csp` telemetry as `eval_csp_cached`.

### Fixed
- **Skip Chrome-discarded tabs when reusing in `createBrowserTab`**: `createBrowserTab` (`reuseExisting=true` and `reattach`) now skips `discarded: true` / `status: "unloaded"` Chrome tabs instead of attaching to sleeping tabs that immediately fail in `ensure_runtime()` / `executeBatch()` with `discarded/unloaded by Chrome`.

## 0.5.4 (2026-11-24)

### Fixed
- **OOPIF sibling disambiguation & scroll-into-viewport**: Cross-origin `<iframe>` CDP input (`dispatchCdpInput` / `_dispatch_cdp_input`) now scrolls the target iframe (and scrollable ancestors) into the visible viewport and re-measures its clamped viewport rect via `window.__fmu.prepIframeTarget` before dispatching mouse coordinates, then runs a read-only `probe` pass using `frameIndex` (`window.top[k] === window`) and `document.hasFocus()` to pin the exact Chrome `frameId` (or Playwright `Frame`) for `focus_and_select`, clearing, and verification — eliminating sibling `actual_len=0` verification failures on multi-field hosted tokenizers such as VGS Collect (`js.verygoodvault.com`).
- **Discarded / unresponsive tab fast-fail**: `executeBatch` and `evaluate` in `extension/background.js` now check `tab.discarded` / `tab.status === "unloaded"` and missing tabs upfront and run a bounded 3s debugger/renderer responsiveness probe (`verifiedRendererTabs`) when attaching or resuming idle tabs, failing immediately with an actionable error instead of hanging 18s per RPC attempt.
- **Attach-only `cua.getTab(...)`**: `CuaNamespace.getTab` no longer passes `window=stripped` when `stripped` is a URL/domain and never silently falls back to `createBrowserTab(...)` on miss, raising a clear `RuntimeError` pointing to `cua.listTabs()` or `cua.createBrowserTab(...)` instead of spawning stray tabs.
- **REPL ergonomics**: Support Python control-flow blocks, `TabHandle.id`, line-iterable `listTabs()`, and `sessionLabel` / `session_label` aliases.

## 0.5.3 (2026-11-23)

### Fixed
- Cross-origin `<iframe>` (OOPIF) inputs in both headless/CDP `BrowserEngine` and the MV3 Chrome extension (`background.js`) now route `fill`/`set`/`type`/`press`/`key` through trusted CDP focus + `SelectAll`/`Backspace`/`Delete` clearing + `Input.insertText` with per-character `Input.dispatchKeyEvent` fallback and hash-only (`FNV-1a` + length) frame verification, instead of calling `setNativeValue` on the outer `<iframe>` or falling back to macOS `AX`.
- Hardened `fmu_ax.swift` (`redactSensitivePreview` + formatted PAN digit verification) and `telemetry.sanitize_error()` (`cvv`/`password`/`pin`/`secret`/`token`/`otp` key-value pairs plus Luhn card numbers and bearer/API tokens) so unmasked payment card digits or secrets never leak into step errors or `~/.fmu/logs/perf-*.jsonl`.

## 0.5.2 (2026-11-23)

### Fixed
- Agent-spawned child tabs (`target="_blank"` / `window.open`) now inherit `opened: true` via `chrome.tabs.onCreated`, and reattaching to pre-existing unclaimed tabs inside Agent tab groups no longer downgrades them to `opened: false`, so "Close All Agent-Opened Chrome Tabs" closes them reliably.
- `retireOwner` and `closeAgentTabs` now drop non-opened claims on retirement, close legacy unowned Agent-group tabs, ungroup preserved user tabs out of closing Agent groups, and prune dead tab IDs from `fmuAgentTabClaims`.
- Persisted `fmuStrictCspHosts` in `chrome.storage.local` to eliminate cold strict-CSP eval retries across MV3 service-worker restarts.
- Auto-detached idle non-screencast CDP debuggers after 5 minutes on the `fmu-keepalive` alarm to avoid lingering Chrome debugger overhead.
- Extended the cold-boot preferred-port extension reconnect grace window to `1.8s` (while keeping warm/fallback fast-fail at `0.35s`) and increased `createBrowserTab` RPC timeout to `15.0s`.

## 0.5.1 (2026-11-22)

### Fixed
- The menu bar "Close All Agent-Opened Chrome Tabs" action now closes every agent tab. It sends `{"closeAgentTabs": true, "all": true}`, and the extension also closes tabs inside agent-titled tab groups (`Agent`, `Devin`, `Codex`, `Claude`, ...) that it has no claim record for.
- Per-session close (`{"closeAgentTabs": true, "owner": ...}`) matches that session's tab group title, and an unknown `owner` closes nothing instead of falling back to every tab.
- Agent tab claims persist in `chrome.storage.local`, so they survive an extension service-worker restart. When a harness exits, its blank tabs close, claims on tabs that no longer exist are dropped, and its remaining tabs stay claimed but unowned.
- The native `fmu-ax` daemon no longer inherits `FMU_RUNTIME_SOCK`, `FMU_LOG_DIR`, or `FMU_TRACE` from whichever process happened to spawn it.

## 0.5.0 (2026-11-22)

First PyPI release since 0.4.4. It also includes the unpublished 0.4.5 work.

### Added
- `fmu replay <trace.jsonl> [-o out.html|out.svg]` (alias `fmu trace-html`) renders a recorded run as a self-contained HTML player or a looping animated SVG. Each frame draws `@u`/`@a` element bounds colored by added, changed, or removed, and a HUD with step latency, engine time, `+/~/-` diff counts, element count, and estimated tokens. Perf logs (`~/.fmu/logs/perf-*.jsonl`) replay as a latency-only timeline.
- `FMU_TRACE=<file>` appends the request, output, and wall-clock ms of every CLI or MCP call to a JSONL trace.
- `"bounds": true` request flag appends `box=x,y,w,h` to web and macOS AX element lines, adds `vp=WxH` (web) or `frame=x,y,w,h` (app) to the header, and carries over to tab/app handles inside REPL `code` requests.
- Per-session agent attribution: the warm daemon identifies the calling harness (Devin, Codex, Claude Code, Antigravity, Gemini, Cursor) via `LOCAL_PEERPID`, so each session gets its own tab namespace, titled and colored Chrome tab group, and scoped cleanup.
- Menu bar and RPC actions to close one session's or all agent-opened Chrome tabs while leaving attached user tabs open.
- Persistent Live View preference (`fmu --live-view on|off`, `~/.fmu/prefs.json`) and vector menu bar / HUD icons.
- Trusted CDP mouse clicks for `isTrusted`-gated targets, `fixed_wait` telemetry, and clearer inline upload errors.

### Changed
- Package metadata declares the license as an SPDX expression (`License-Expression: AGPL-3.0-only`, with `LICENSE` and `ATTRIBUTION.md` as license files) and builds with setuptools 77+.
- License is now open source `AGPL-3.0-only` with Section 7 attribution terms (`LICENSE`, `ATTRIBUTION.md`). `fmu --version` and MCP `serverInfo.title` print the attribution. Contributions need a one-time CLA (`CLA.md`).
- README leads with a one-command `uvx` quickstart, a `uvx`-based MCP config, and a Proof section.

### Fixed
- Narrower exception handlers and a fail-closed cursor probe.
- `reuseExisting` now rebinds existing sessions.
- The native `fmu-ax` daemon is replaced whenever a different binary started it (tracked in `/tmp/fmu-ax.sock.bin`). Previously, a daemon left running by another install, such as 0.4.4 via `uvx`, kept serving requests with old behavior after an upgrade.
