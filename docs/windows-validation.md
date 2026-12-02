# Windows port validation and handoff

Updated: 2026-12-02 (Asia/Shanghai).

Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use).
This contribution remains under AGPL-3.0-only and the terms in `ATTRIBUTION.md`.

## 2026-12-02 Antigravity acceptance report follow-up

The user's Antigravity acceptance at `74e309c` passed real Chrome/headless
Chinese form flows, handle persistence, diff/cleanup, Explorer UIA/screenshot/OCR,
Live View target transitions and explicit Stop/Resume gating. Native set/click
and Quit were correctly marked untested on the occupied desktop; the report did
not claim measured zero focus/cursor drift.

It found an intermittent first daemon start exiting with code 1, with stderr
discarded, and preview frame notifications using `agent=default`. Code commit
`b297810` preserves complete boot stderr in a per-start file beside the runtime
spawn lock (`%LOCALAPPDATA%/fmu/daemon-boot/` by default). Exit/timeout errors
include that path and a sanitized final-line summary. Failure is surfaced, not
silently retried. Discovery publication now retries brief Windows sharing
violations while holding the daemon lock; failed spawn-lock acquisition is
reported. The original exit's exact cause cannot be recovered without its lost
stderr, so elimination of that particular intermittent condition is not claimed.

All browser preview frame paths carry their session's agent identity. Late
frames from detached or unknown Chrome tabs are ignored. `visible` remains the
helper's observed value (approximately 200ms refresh), and hiding intentionally
retains the tray helper; both semantics are now documented.

Local follow-up checks passed: **8/8 desktop/startup tests**, **7/7 status tests**,
and **25/25 portable CLI/replay/MV3 regressions**. These include a real failed
boot with retained traceback and successful subsequent startup, four concurrent
cold calls sharing one daemon, injected transient discovery sharing failure,
and inline/screencast agent identity. The installed MCP and restarted runtime
also passed a real Chrome form with decoded Chinese receipt and owned-tab
cleanup, measuring **0.0 px cursor movement and 0 focus changes**. Chrome bridge
reconnected with `connected=true`.

Final isolated cloud validation at `b297810` passed **135/135 Windows tests**
in 397.93 seconds and **25/25 portable regressions** in 13.392 seconds
(**160 total**), with both jobs successful:
https://github.com/Minggle/faster-mac-use-windows/actions/runs/46802104965

## 2026-12-01 Live View completion follow-up

Final combined isolated Windows acceptance passed at code commit
`28e28dc23d04185761591bb4b31593791d612e63` on December 2:
**131/131 E2E/native/status/Live View tests** in 391.78 seconds, plus
**25/25 portable CLI/replay/MV3 regressions** in 13.899 seconds (**156 total**).
Both `win-probe` and `win-e2e` completed successfully. Evidence:
https://github.com/Minggle/faster-mac-use-windows/actions/runs/46797168059

The follow-up completes session controls and preview validation. Native preview
frames now persist between capture ticks, use a helper-owned file, and clear old
errors/frames when targets change. IPC menu work completes on a worker and its
results are applied on the window thread; obsolete menu results are discarded.
Quit closes the UI and requests daemon shutdown without blocking the message
loop. Native highlighting checks both the HWND and PID. Snapshot exports include
the observed helper state and its displayed source image.

Local checks on this host:

- Cross-platform E2E: **91/91 passed**, 271.076 seconds.
- Direct `tests/test_fmu.py` portable classes (`TestTraceReplay`,
  `TestTraceBoundsLive`, `TestReplTabErgonomics`): **25/25 passed**.
- Status/session tests: **6/6 passed**; real headless tabs, owned-session close,
  stop/resume, concurrency, target clearing and daemon quit included.
- Desktop safety tests: **5/5 passed**, including three real daemon shutdown
  cycles. The IPC server now finishes its response before teardown, addressing
  a locally observed connection reset during shutdown.
- Background bridge transport regression: **1/1 passed**.
- Python compileall and `git diff --check`: passed.
- Installed Antigravity MCP command: initialization, headless form submission,
  UTF-8 values and owned-tab cleanup passed; final guard measured **0.0 px cursor
  movement, 0 focus changes**. An earlier deployment check observed one focus
  change on this in-use desktop and is not counted as invariant acceptance.

Antigravity plugin files were refreshed with the local Windows executable.
On December 1, the browser bridge was disconnected because the installed FMU
extension was in Chrome while only Edge was running. On December 2 the user
opened Chrome and authorized future Chrome launches. The real Chrome MV3 bridge
then reported **connected=true**. The installed Antigravity MCP completed a real
Chrome form submission with Chinese text and closed its owned test tab, with
**0.0 px cursor movement and 0 focus changes**. No user tab was closed.

The first isolated run of this follow-up at `1ff03d4` passed 127/129 tests.
The two failures were acceptance-fixture problems: no identifiable agent parent
on GitHub (the session test now supplies an explicit Antigravity identity), and
OCR could not recognize a readable but downscaled Submit label (the compact
preview test now compares rendered pixels with the real source image). Neither
assertion was removed. The next run at `9f819f1` passed **130/130** Windows E2E,
status, transport and Live View tests in 387.65 seconds. Its additional portable
suite passed 24/25; the synthetic extension fixture could lose its endpoint when
the default port became free and `wait_connected()` recovered that preferred
port. The synthetic fixtures now request isolated ephemeral ports. The updated
25-case portable suite passes locally and in the final combined cloud run.
Code commit `28e28dc` also clears target-specific fields when
the shared notifier omits them during an app-to-browser transition. A direct
shared-notifier regression verifies that old native capture errors and cursor
coordinates do not survive, while partial updates for the same target retain
their current frame.

Native/Live View evidence (130/130):
https://github.com/Minggle/faster-mac-use-windows/actions/runs/46614729393

Screenshots from that run and the final `28e28dc` run were inspected: compact/large native previews contain
the real target controls, the control menu fits within the panel, and the browser
preview export contains the actual form. These are distinct from the earlier
waiting-screen artifact. Multi-monitor and other DPI/GPU hardware remain outside
the verified matrix.

## 2026-11-30 Windows desktop follow-up (Antigravity only)

The Windows/Antigravity follow-up passed isolated Windows CI at code commit
`13fc1ad4f06d6a848e6dea44898dc609fe5a1883`: **122/122 tests** in 346.93 seconds,
with both `win-probe` and `win-e2e` successful. This comprises 91 cross-platform
tests, 26 real native Windows tests, four read-only Windows regressions and one
real loopback transport regression. No skips/xfails were added.

Evidence: https://github.com/Minggle/faster-mac-use-windows/actions/runs/46378198341

Changes are on `codex/windows-antigravity-hardening` in
`Minggle/faster-mac-use-windows`; no upstream branch or default branch was changed.
Historical and intermediate failures below are retained to distinguish them
from the final isolated acceptance. Hardware-specific coverage limitations at
the end of this document still apply; this Windows host cannot rerun macOS.

This host uses Python 3.11.9 and 150% display scaling. Antigravity's installed
plugin already pointed at `E:\My_Code_Space\faster-mac-use-windows\.venv\Scripts\fmu.exe`.
The two reported conversations were inspected read-only. They included an
incorrect run of the macOS acceptance suite, PowerShell JSON argument quoting
errors, and an earlier bridge-port conflict.

Corrections in the working tree:

- Windows setup now writes an absolute executable for the current environment;
  it never silently chooses upstream `uvx` on Windows. `python -m fmu` works.
- Antigravity routing instructions and MCP descriptions include Windows UIA,
  supported background operations, stdin JSON usage and platform boundaries.
- MCP native/browser operation errors set `isError=true` rather than reporting
  successful tool execution with an error body.
- Cursor observation uses a stable per-monitor thread DPI context and restores
  it. Lazy UIA DPI initialization previously produced a false 225.62px jump.
- PrintWindow captures in the target's DPI context, scales to physical pixels,
  and uses the full window frame consistently with OCR. At 150%, OCR previously
  mapped the Submit button onto the status label; the real OCR-click test now
  passes without input injection.
- Test processes no longer create console windows. Failed fixture startup cleans
  up owned windows. Modern Notepad is located by a unique test document rather
  than its short-lived launcher PID.
- Native fixtures **require `FMU_INTERACTIVE_TEST_DESKTOP=1`**. They deliberately
  change focus/cursor during setup and may only run on an idle dedicated test
  desktop. Never enable that flag on the user's active desktop. CI sets it on
  its own Windows runner. This gate does not affect the production backend.
- The oversized-download socket test closes its temporary extension browser
  before connecting a raw test client, avoiding the real extension's reconnect
  race. A superseded bridge socket no longer fails the replacement's RPCs.

Observed validation:

| Check | Result |
| --- | --- |
| Original native baseline | 26 tests, 23 errors; mostly fixture foreground setup |
| Original cross-platform baseline | 91 tests, one oversized-download socket error |
| Native run after DPI/fixture fixes | 25/26; remaining modern Notepad launcher issue |
| Targeted modern Notepad + real CDP workflow after fix | Passed |
| Last full native run on active desktop | 24/26; protected input gained a space and focus-negative assertion failed; not accepted as a clean run |
| Targeted oversized-download regression | Passed |
| Final CLI/REPL/headless/screenshot selection | 46/46 in 121.057s; no visible browsers |
| Setup, MCP handshake and error propagation selection | 3/3 |
| Read-only desktop safety tests | 3/3; native-suite gate runs zero fixture tests |
| Installed Antigravity MCP command smoke test | Handshake, real headless pricing interaction, `ENT-1000-OK` receipt and owned-tab close all passed |
| Python compileall and git diff whitespace check | Passed |
| Final isolated Windows CI at `13fc1ad` | **122/122 passed**, native focus/cursor/OCR and modern Notepad included |

The user reported disruption from the acceptance fixtures. Those runs were
stopped/finished and their leftover windows closed. No further focus-changing
tests may run on this desktop. All post-correction checks above are headless or
read-only. Native full-suite acceptance subsequently passed on the dedicated
GitHub Windows runner. macOS regressions and multi-monitor/other DPI combinations
remain unverified for this follow-up.

The five Antigravity plugin files were updated in place after saving a backup
under `reports/antigravity-before-20261130/`. No other harness was installed or
configured. The editable runtime was restarted; existing Antigravity MCP
processes may need to reconnect to load the updated stdio handler.

The bridge initially reported `connected=false`: the extension was registered
in Chrome's Default profile while only Edge was running. The user subsequently
opened Chrome. The bridge now reports `connected=true`, port 19222, extension
0.5.7. Using the installed Antigravity MCP command, a real inactive Chrome tab
completed a local form with Chinese and English text, returned the exact receipt,
and closed successfully. The 24-sample intrusion report showed 0 focus changes,
0.0px cursor drift and a passing background invariant. No existing user tabs
were operated on. Evidence: `chrome-background-smoke.log`.

Follow-up work uses real Chromium MV3 extensions in **new headless mode by
default**, including the extra-extension helper and CDP fixtures. Visible
browser fixtures require the dedicated-desktop opt-in. The full 91-case suite
can therefore run without opening browser windows. This still exercises the
real extension service worker, debugger input and download APIs; it does not
replace dedicated-desktop native focus acceptance.

Additional regressions exposed a cold-start timeout: the daemon was allowed
only approximately 1.2 seconds to initialize. Startup now polls readiness up to
a 10-second monotonic deadline and still detects early process exit. A real
daemon bootstrap delayed by 1.6 seconds passes. The read-only Windows regression
suite now passes 4 tests. A real loopback transport regression also verifies
that an unrelated failed handshake cannot fail an active extension RPC.

The concurrent-session fixture schedules its response in requestAnimationFrame.
Its test now explicitly waits for the expected success text, while retaining the
receipt and session-isolation assertions. A generic extra animation-frame wait
was tried but did not remove the intermittent failure and was removed; production
DOM-settling timing remains unchanged. The complete headless cross-platform run
then passed **91/91 in 277.145s** (`windows-cross-headless-final2.log`). Because
the animation-frame experiment was removed while that process was running,
the unchanged production timing is also verified by a separate targeted run of
the concurrent-session tests. Isolated CI subsequently passed all 122 tests at
the exact code commit `13fc1ad`, including the concurrent-session test and daemon
shutdown lifecycle.

Local logs are retained under `reports/windows-20261130/` (ignored diagnostics).

## Historical acceptance status (2026-11-29)

**M4 automated acceptance is complete.** Windows run `46266221099` passed all **117 tests** at `f7d3f84`, with both `win-probe` and `win-e2e` successful. Local macOS regression passed **74/74**, and cross-platform/adversarial regression passed **99/99** plus 39 subtests. Hardware-specific manual checks remain listed below.

- Development branch: `feat/windows-support`.
- Push target: `fork` (`Minggle/faster-mac-use-windows`), never `origin` or `main`.
- Implementation baseline: `9505421` (Windows backend and E2E suite).
- M4 corrections: `beca3c8`, `9a30123`, and `f7d3f84`; documentation checkpoint `fbf5d37`.
- Source conversation: Antigravity `6eadb8ce-9d37-41f7-bc70-7dcb61f1fb4a`, “Windows Platform Cross-Platform Refactoring”.

## Changes reviewed and completed locally

- Windows CLI/MCP stdio uses UTF-8; subprocess readers specify UTF-8.
- The native positive-test fixture uses real Win32 controls with UIA providers. A custom canvas remains an unsupported-control negative case. Windows E2E assertions were not disabled or marked skip/xfail.
- Test windows are shown without activation. Module handles use pointer-sized ctypes signatures.
- Foreground identity includes the HWND with pointer-sized signatures, and the intrusion guard samples at stop to cover short final actions.
- Standard Button actions use direct owner notifications, and standard Edit/ListBox controls use background value/selection/scroll messages; their UIA providers can otherwise activate the window. Unknown button styles remain explicitly unsupported.
- Visible CDP tabs are created with `Target.createTarget(background=true)`. Navigation retries preserve safe pending read steps and handle redirect chains.
- The real Win32 fixture uses a readable TrueType font for OCR; no OCR results are synthesized.
- Notepad/edit text uses UIA TextPattern and supported Win32 text readback. RichEdit background text fallback is available.
- Browser renderer child windows can identify excluded web content when UIA exposes only browser chrome. A proposed fallback that claimed pruning solely because a window was not minimized was removed.
- Platform protocols now describe the IPC methods actually used by the CLI; backend factories and Windows types pass platform-specific static checks.
- English and Chinese README instructions cover installing this branch, MCP configuration, Chrome/Edge extension setup, and Windows limitations.

## Executed checks

| Check | Result |
| --- | --- |
| `python -m compileall -q src tests` | Passed |
| `python -m ruff check --select E9,F src tests` | Passed |
| mypy Windows target: Windows backend, base protocols, guard, CLI | Passed, 14 files |
| mypy macOS target: macOS backend, base protocols, guard, CLI | Passed, 11 files |
| `pytest tests/test_e2e_cross_platform.py tests/test_adversarial_fixtures.py -q` | 99 passed, 39 subtests passed |
| `pytest tests/test_e2e_windows.py --collect-only -q` on macOS | 26 tests collected; **not executed on Windows** |
| `python tests/test_fmu.py` on macOS | **74 passed**, with Calculator temporarily running in English; original language restored |
| `python -m build --wheel --no-isolation` | Passed; Windows modules and platform dependencies included |
| Earlier Windows CI at `9505421` | 100 passed, 17 failed |
| Windows CI at `fbf5d37` | 106 passed, 11 failed |
| Windows CI at `9a30123` | 115 passed, 2 failed (focus invariants) |
| Windows CI at `f7d3f84` | **117 passed** in 352.43s; both jobs successful |
| Real visible Chrome CDP smoke test on macOS | Background target creation and complete form receipt passed |
| Local MV3 bridge after reload | `connected=true`, extension version `0.5.7` (matches manifest) |

The local cross-platform run used Python 3.11.18. The system Python 3.9 is below the project's supported version; use the checkout virtual environment.

The original macOS suite assumes English Calculator application/control labels. On this Chinese-language desktop, the first run was 63/74 because `Calculator` did not match `计算器`. Validation temporarily set **only Calculator's** `AppleLanguages` preference to English, ran the unchanged real desktop operations, and restored the original preference in `finally`. A version-specific left-to-right display marker is normalized before asserting the exact value `8`. Focus/cursor limits, numeric results, and all tests remain enabled. The final full run was 74/74 in 40.950 seconds.

Windows CI progression:

- https://github.com/Minggle/faster-mac-use-windows/actions/runs/46242839732 — baseline, 100/117.
- https://github.com/Minggle/faster-mac-use-windows/actions/runs/46262523818 — 106/117.
- https://github.com/Minggle/faster-mac-use-windows/actions/runs/46264651246 — 115/117.
- https://github.com/Minggle/faster-mac-use-windows/actions/runs/46266221099 — **117/117 passed** at `f7d3f84891f3a7f8a03877536ace35c8eaec139e`.

The 117 Windows-run tests comprise 91 cross-platform cases and 26 native Windows cases. They execute real Win32/UIA, PrintWindow/WinRT OCR, Notepad, CDP and MV3 operations. No skip/xfail or native API mocks were added to make this run pass. Foreground and cursor invariants remain enforced; focused diagnostic assertions now identify the exact operation if they regress.

## Handoff and local integration

The user authorized Codex to complete development and pause Antigravity. The desktop conversation acknowledged `FMU-CODEX-TAKEOVER-20261129`: the entire teamwork team and descendants were terminated, with zero active subagents/background tasks, and history retained. Final results will be sent to that same desktop conversation; the Antigravity CLI could not resolve its ID.

The repository's AGENTS.md deployment-copy target `/Users/lfan/Project/agent/scripts/fmu/` does not exist here. The checkout is installed editable in `.venv`; its runtime was restarted, the existing MV3 extension reloaded, and the bridge reported `connected=true`. Antigravity's installed plugin configuration still invokes upstream PyPI through `uvx`; it is not claimed to be upgraded by these source changes.

Type-check commands:

```sh
.venv/bin/python -m mypy --platform win32 --follow-imports=silent --ignore-missing-imports src/fmu/platform/windows src/fmu/platform/base.py src/fmu/guard.py src/fmu/cli.py
.venv/bin/python -m mypy --platform darwin --follow-imports=silent --ignore-missing-imports src/fmu/platform/macos src/fmu/platform/base.py src/fmu/guard.py src/fmu/cli.py
```

## 待真机人工验证项

These are outside the hosted runner's coverage and must not be counted as core CI passes:

- Multiple physical displays and moving windows between displays with 125%/150%/200% scaling.
- Standard-user control of an elevated application: verify the explicit UIPI error without elevation or foreground fallback.
- Non-English OCR language packs and machines with no OCR Feature-on-Demand language installed.
- Windows 10/11 application-specific behavior for GPU-rendered or protected windows, modern Notepad variants, and custom controls without UIA patterns.
- Long-lived logged-in Chrome/Edge profiles, real extension permissions and repeated multi-agent usage on a user's desktop.
