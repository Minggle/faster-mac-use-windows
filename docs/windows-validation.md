# Windows port validation and handoff

Updated: 2026-11-29 (Asia/Shanghai).

Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use).
This contribution remains under AGPL-3.0-only and the terms in `ATTRIBUTION.md`.

## Acceptance status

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
