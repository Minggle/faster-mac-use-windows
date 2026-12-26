---
name: zero-token-web-qa
description: Audit localhost and public web apps in ~84 ms per step using fmu headless tabs, layoutAudit(), console/network errors(), compact DOM diffs, and traceable fmu replay artifacts instead of costly screenshot loops.
license: MIT
---

# Zero-token web QA (`fmu` headless)

Verify web UI changes in headless Chromium (`~84 ms` p50, zero focus steals, no extension required) and only capture screenshots when visual inspection is actually needed.

## Fast QA pass (1 batched MCP turn)

```javascript
const tab = await cua.createBrowserTab("headless", "http://127.0.0.1:3000");
await tab.setViewport(1280, 800);
const desktop = { audit: await tab.layoutAudit(), errs: await tab.errors() };
await tab.setViewport(390, 844);
const mobile = { audit: await tab.layoutAudit(), errs: await tab.errors() };
await tab.close();
return { desktop, mobile };
```

## Shell QA quick loop

```bash
fmu open http://127.0.0.1:3000 --headless
fmu snapshot -i
fmu click @u2
fmu diff
fmu close
```

## Record shareable traces (`fmu replay`)

- Set `FMU_TRACE=/tmp/qa-trace.jsonl` during CLI or MCP runs to record `@uN` bounding boxes, diffs, and per-step latency.
- Render an interactive player or looping SVG: `fmu replay /tmp/qa-trace.jsonl -o /tmp/qa.html` (or `-o /tmp/qa.svg`).

## Verification rules

- Prefer `layoutAudit()`, `errors()`, and `tab.diff()` before taking full-page screenshots.
- When a click or submit produces no change, inspect `tab.errors()` and `elementFromPoint` before retrying.
- Always close headless tabs (`tab.close()` or `cua.closeMyTabs()`) after capturing proof.
- To report FMU QA or replay bugs, draft via `report_issue` (or `fmu report-issue ... --json`) with `confirmedByUser: false`, confirm the draft with the user before submitting (`confirmedByUser: true`), and never include secrets, PII, or raw home paths.
