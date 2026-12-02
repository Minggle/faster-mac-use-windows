# Windows desktop and Live View coverage

Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use).
AGPL-3.0-only and ATTRIBUTION.md apply.

This supplements the original Windows port design. Its earlier statement that
Windows has no HUD implementation is superseded by the native Live View work.

## User-facing operation

- Desktop controls: `cua.getApp(name)` provides snapshots, supported background
  clicks, value setting, selection, scrolling, menu actions, screenshot and OCR.
- Browser controls: headless Playwright and the real Chrome/Edge MV3 bridge remain
  available, with isolated agent tabs and user-tab protection.
- Preview: `cua.liveView(true)` / `{"liveView":true}` / `fmu --live-view on`.
  Default is **off on Windows**. No helper starts during normal disabled use.
- Preview panel: current target/state/agent, native or browser frame, virtual
  cursor, Stop/Resume, compact/large layout, draggable title and saved position.
- Tray: left click toggles preview, right click exposes controls inside the same
  non-activating panel. No focus-stealing popup menu is used.
- Controls: reset position, reset runtime state, enumerate agent sessions, close
  a chosen session's owned tabs or all owned tabs, hide preview, quit UI/runtime.
- Native target highlight: a hollow, click-through, non-activating border. It
  expires automatically; no target is raised or moved. When no native HWND is
  known (for example a browser-only target), an explicit error is returned.
- Inspection: `menuOutline`, `menuAction`, `statusBar`, `dumpUiSnapshots` expose
  the state and supported controls. Visibility reports the helper's observed
  state rather than treating an enabled preference as a displayed window.

## Implementation

`windows/status.py` persists preferences and last-operation metadata using
cross-process locks and atomic replacement. The user stop latch remains shared
with CLI/MCP and interrupts operations independently of the UI process.

`windows/live_view.py` owns its Win32 message loop in an isolated helper process.
Its panel uses `WS_EX_NOACTIVATE`, `SW_SHOWNOACTIVATE`, `SWP_NOACTIVATE` and returns
`MA_NOACTIVATE` for mouse activation. It never calls global input injection,
SetForegroundWindow or SetCursorPos. GDI renders Pillow frames. A tray icon is
removed when the helper exits. A kernel lock prevents duplicate helpers.

Browser previews reuse the existing screenshot/screencast pipeline. Native
previews use the selected HWND and PID and refresh at approximately 2 Hz while
shown. Preview capture never restores a minimized target. Files live alongside
the selected preferences under `windows-ui/`, respecting `FMU_HOME` / `FMU_PREFS`.

## Platform boundaries

An honest Windows port cannot provide Apple's Continuity/iPhone Mirroring,
AppKit menu-bar objects, AX private cross-Space APIs or Apple Vision itself.
Their portable functions use Win32/UIA, a tray/panel and Windows OCR. No claim is
made that macOS-specific APIs exist on Windows.

Windows does not support a universal background equivalent of arbitrary
keyboard chords or drag/swipe for every application. Unsupported controls
remain explicit errors rather than violating the no-focus/no-cursor invariant.
UIPI, protected windows and missing OCR language packs remain OS restrictions.
Browser-only native highlighting, multiple physical monitors and all DPI/GPU
combinations are not claimed as verified coverage.

## Validation

`test_windows_status.py` exercises persistence, stop/resume, concurrent writers
and exported source previews without opening any window. `test_windows_live_view.py`
requires `FMU_INTERACTIVE_TEST_DESKTOP=1` and runs only on an isolated runner.
It exercises real native/browser frames, panel controls, visibility, shutdown,
focus/cursor invariants and screenshots. See windows-validation.md for exact
commit/run evidence; green older runs do not certify later edits.

`liveView` is the persisted preference; `visible` is the helper's last observed
state and may lag a toggle until its next approximately 200ms tick. Hiding keeps
the tray helper running; Quit exits it and the runtime. Cold-start stderr is
retained under `daemon-boot/` beside the runtime discovery/spawn-lock path, and
startup errors include the log path plus a sanitized final-line summary.
