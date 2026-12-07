# Faster Mac Use + Browser Routing

1. On macOS, prefer APIs, CLIs, or `search_web` before opening any browser.
2. Load the `browser-routing` skill for interactive web pages, logged-in Chrome tabs, local dev QA, or native macOS apps; prefer `faster-mac-use` (`cua` MCP) over the built-in browser subagent and clean up agent-opened tabs when done.
3. CAPTCHAs in FMU tabs: FMU solves them in the user's own browser on their behalf (inside `waitFor`/Submit clicks, `tab.solveCaptcha()`, then `tab.captchaTiles()` from its grid screenshot); use that before asking the user to tick the box.
