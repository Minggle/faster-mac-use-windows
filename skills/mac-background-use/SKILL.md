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
- Submit authorized, matched logins and 2FA via Agent Autofill handles (`browser-routing`) and resume.
- Unresolved CAPTCHA after `waitFor`? Use `tab.keep("human verification")` and `tab.waitForCaptchaClear(120000)`.
- Clean up agent-opened tabs with `cua.closeMyTabs()`; user tabs are never closed unless explicitly forced.

## Native macOS apps (`fmu-ax` Swift daemon)

- Shell one-liner: `fmu app Calculator click 7 Multiply 6 Equals`
- REPL / MCP: `app = cua.getApp("Notes")`, inspect once with `app.snapshot()`, act by stable `@aN` IDs or labels, and read incremental deltas via `app.diff()` (`<1 ms` dirty subtree updates).
- For `<canvas>`, Electron, or custom-rendered views (`# ax_blind`), healthy AX and `window_chrome_only` reads add no extra captures (existing empty-AX / Continuity auto-OCR respects `ocr: false`). Call `app.ocr()` (Apple Silicon `Vision.framework`, requires Screen Recording) for `@o1..@oN`, or named `app.click("Exact Label")` for single-pass fresh exact-window OCR recovery (unique exact normalized label only; no substring match, stale cache click, auto-`set`/`longPress`, or retries). Never confuse missing Accessibility (`AXIsProcessTrusted=false`) or denied Screen Recording with AX blindness.
- Run Chrome + native apps simultaneously in one turn with `{"parallel": [...]}` and isolate each agent's virtual cursor.

## Safety rules

- Never focus-steal, move the OS pointer, or read Chrome's remote debugging port file.
- Confirm other submissions, irreversible writes and payments first.
- **Issue reporting:** Draft FMU bugs via `report_issue` (or `fmu report-issue ... --json`) with `confirmedByUser: false`, confirm the draft with the user before setting `confirmedByUser: true`, and never include secrets, PII, or raw home paths.
- `[USER_STOPPED]` stops everything immediately, including retries, handoff and checks. Never relax `bg_policy_violation` or bypass it via handoff.
- On `bg_click_noop`, read the control state first with `app.snapshot()` or scoped OCR. The click may have landed. Never replay it.
- **Visual handoff** — Try FMU background AX and scoped OCR first. Pause at the last confirmed state if the target remains unclear (`# ax_blind`, opaque canvas) or FMU cannot drag or align it precisely.
- With no actions queued, take an `app.snapshot()` baseline on that window or read the relevant label with `app.ocrValue(clip={"x":20,"y":40,"w":180,"h":30})` (window-relative points).
- Offer the user a manual handoff to Skydive (ChatGPT for macOS) for that step alone. Never launch or control it. There is no CLI/MCP API or shared Stop.
- Omit accounts, credentials, private URLs, clipboard contents and screenshots.

```text
Goal: <intended result>
Confirmed steps: <last verified window state>
Remaining visual action: <one drag or alignment>
Acceptance check: <expected label or alignment>
```

Wait for the user to return control. Check `app.diff()` against the AX baseline or reread the same OCR clip. Ask the user to confirm purely visual alignment.
