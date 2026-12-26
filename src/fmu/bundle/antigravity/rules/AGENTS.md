# Faster Mac Use + Browser Routing

On Windows or macOS, prefer the `faster-mac-use` (`cua` MCP) engine and the bundled `browser-routing` skill over the built-in browser subagent for live web pages, logged-in Chrome tabs, local dev QA, and native Windows/macOS apps:

1. Use APIs, CLIs (`gh`, `youtube_transcript_api`, `yt-dlp --skip-download`), or `search_web` before opening any browser.
2. Load the `browser-routing` skill before interactive browser or native desktop work, and clean up finished agent-opened tabs with `cua.closeMyTabs()`.
3. Use `cua.createBrowserTab("headless", url)` for public or local pages, `cua.createBrowserTab("chrome", url, {sessionLabel: "<task>"})` for logged-in Chrome tabs via the MV3 bridge (`ws://127.0.0.1:19222/ext`, never probing `DevToolsActivePort`), and `cua.getApp("AppName")` for native Windows/macOS apps.
4. Batch chained actions (`.click().waitFor().diff()`) into one `cua` turn without blind sleeps.
5. For authorized access, submit the matching saved login and 2FA via Agent Autofill handles and resume without prompting. Confirm other submissions and payments.
6. CAPTCHAs in FMU tabs: FMU solves them in the user's own browser on their behalf (inside `waitFor`/Submit clicks, `tab.solveCaptcha()`, then `tab.captchaTiles()` from its grid screenshot); ask for CAPTCHA help only after FMU fails.

On Windows use UIA controls, keep unsupported background operations explicit, and use JSON on stdin for PowerShell CLI calls. The Windows test suites are `tests/test_e2e_windows.py` and `tests/test_e2e_cross_platform.py`; `tests/test_fmu.py` includes macOS-only acceptance cases. Close test-owned windows and tabs even when a test fails.

Windows Live View is available but must remain off unless the user asks to see it. Use `cua.liveView(true)` or the top-level `liveView` parameter; `false` hides it. Stop/Resume, zoom, tray controls and native target highlighting are implemented without foreground activation. Do not enable the interactive test-desktop flag on the user’s desktop.
