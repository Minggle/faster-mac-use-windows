# Windows port validation and handoff

Updated: 2026-11-29 (Asia/Shanghai).

Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use).
This contribution remains under AGPL-3.0-only and the terms in `ATTRIBUTION.md`.

## Acceptance status

**M4 is not complete.** The local fixes below have been committed, but their Windows CI run has not started. Do not treat the earlier failing run as validation of the new code.

- Development branch: `feat/windows-support`.
- Push target: `fork` (`Minggle/faster-mac-use-windows`), never `origin` or `main`.
- Implementation baseline: `9505421` (Windows backend and E2E suite).
- M4 correction: `beca3c8` (`fix(windows): harden UTF-8 IPC and background native control tests`).
- Source conversation: Antigravity `6eadb8ce-9d37-41f7-bc70-7dcb61f1fb4a`, “Windows Platform Cross-Platform Refactoring”.

## Changes reviewed and completed locally

- Windows CLI/MCP stdio uses UTF-8; subprocess readers specify UTF-8.
- The native positive-test fixture uses real Win32 controls with UIA providers. A custom canvas remains an unsupported-control negative case. Windows E2E assertions were not disabled or marked skip/xfail.
- Test windows are shown without activation. Module handles use pointer-sized ctypes signatures.
- Foreground identity includes the HWND, and the intrusion guard samples at stop to cover short final actions.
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
| `python tests/test_fmu.py` on macOS | 63 passed, 11 failed, 74 total |
| `python -m build --wheel --no-isolation` | Passed; Windows modules and platform dependencies included |
| Earlier Windows CI at `9505421` | 100 passed, 17 failed; win-probe passed, win-e2e failed |

The local cross-platform run used Python 3.11.18. The system Python 3.9 is below the project's supported version; use the checkout virtual environment.

The macOS failures involve Calculator discovery and dependent menu-bar/telemetry assertions. This machine exposes Calculator as `计算器`, while the test suite requests `Calculator`; native execution returned `Error: app not found (Calculator)`. The previously recorded handoff baseline was 62/74. The new result exceeds that baseline but **does not satisfy an all-green macOS acceptance gate**. No tests were skipped, no assertions were relaxed, and desktop failures are still outstanding.

Earlier Windows run: https://github.com/Minggle/faster-mac-use-windows/actions/runs/46242839732

## Resume checklist

1. Push the local commits using `git push fork feat/windows-support`. Two attempts were stopped before execution because the automatic permission reviewer timed out. The tool requires user guidance or explicit approval before another retry. This is not a GitHub authentication rejection.
2. Follow the push-triggered `win-probe` workflow and inspect both `win-probe` and `win-e2e`. The full suite currently contains 117 tests. Fetch failure logs and fix causes without skipping tests, weakening assertions, or injecting foreground input.
3. Re-run local syntax, lint/type checks and appropriate regressions before additional pushes. Resolve the macOS Calculator locale/environment failures before declaring the original all-green acceptance goal complete.
4. The repository's AGENTS.md deployment-copy target `/Users/lfan/Project/agent/scripts/fmu/` does not exist on this machine. Do not create another user's directory as a substitute. Installed-runtime synchronization needs the actual destination.
5. Finish the Windows CI cycle and update this report with the exact verified commit and run URL. Send the resulting status to the Antigravity conversation above.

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
