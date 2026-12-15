---
name: mac-background-use
description: Drive signed-in Chrome tabs and native macOS apps in the background with 0.0 px cursor drift, zero focus steals, and zero Chrome 144 consent popups using faster-mac-use (fmu).
license: MIT
---

# Mac background use (`fmu`)

Automate logged-in Chrome and native macOS apps while the user keeps typing. Never hijack the physical cursor, foreground focus, or `NSPasteboard`.

## Setup check

- Verify `fmu doctor` (or `cua.getBridgeStatus()` in MCP).
- Missing Chrome bridge: run `fmu extension install` and load unpacked `~/.fmu/extension`.
- Missing Accessibility permission: run `fmu doctor --fix`.

## Signed-in Chrome (0 popups, `"Agent"` tab group)

- Open or reuse an unfocused tab via MV3 (`ws://127.0.0.1:19222/ext`):
  `tab = cua.createBrowserTab("chrome", url, sessionLabel="Task")`
- Prefer `tab.snapshot()` once, then `tab.click("@u1").fill("@u2", "val").waitFor("Saved").diff()` so only `+/~/-` changes enter context.
- For CAPTCHA/login gates, let `waitFor` soft-solve in-page or pin with `tab.keep("human verification")` and wait via `tab.waitForCaptchaClear(120000)`.
- Clean up agent-opened tabs with `cua.closeMyTabs()`; user tabs are never closed unless explicitly forced.

## Native macOS apps (`fmu-ax` Swift daemon)

- Shell one-liner: `fmu app Calculator click 7 Multiply 6 Equals`
- REPL / MCP: `app = cua.getApp("Notes")`, inspect once with `app.snapshot()`, act by stable `@aN` IDs or labels, and read incremental deltas via `app.diff()` (`<1 ms` dirty subtree updates).
- For `<canvas>`, Electron, or custom-rendered views (`# ax_blind`), healthy AX and `window_chrome_only` reads add no extra captures (existing empty-AX / Continuity auto-OCR respects `ocr: false`). Call `app.ocr()` (Apple Silicon `Vision.framework`, requires Screen Recording) for `@o1..@oN`, or named `app.click("Exact Label")` for single-pass fresh exact-window OCR recovery (unique exact normalized label only; no substring match, stale cache click, auto-`set`/`longPress`, or retries). Never confuse missing Accessibility (`AXIsProcessTrusted=false`) or denied Screen Recording with AX blindness.
- If non-text visual control is still needed after scoped OCR/screenshot, ask the user before optional handoff to a host-provided computer-use tool (only if actually exposed in the active harness) or manual takeover (e.g. Skydive in the ChatGPT desktop app for macOS, which has no CLI/MCP API).
- Run Chrome + native apps simultaneously in one turn with `{"parallel": [...]}` and isolate each agent's virtual cursor.

## Safety rules

- Never focus-steal, move the OS pointer, or read Chrome's remote debugging port file.
- Stop before irreversible writes, form submissions, or payments unless explicitly approved.
