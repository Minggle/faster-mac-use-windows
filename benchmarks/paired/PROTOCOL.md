# Paired desktop test • protocol 1

Frozen December 13, 2026 before fixture trials. This is a deterministic tool test, independent of Cua Driver Bench. No model, agent policy or token price is involved.

## What counts

Use one logged-in macOS 26 desktop, one Chrome installation, FMU 1.0.0 and standalone Cua Driver 0.73.7 over local text-only stdio MCP. Use only temporary profiles, loopback data, a disposable AppKit target and a separate foreground typing window. No logged-in browser, existing-profile grants, settings edits, screenshots or permission requests. FMU uses headless Chrome, Driver uses its own isolated browser. Report this difference. A route that needs more permissions is unavailable, never silently replaced by another.

For each seed 0–9 and each task below, randomize tool order with Python Random(414) and keep both attempts together. Each tool gets a fresh client/transport, then a first (cold) and second (warm) job in that session. Allocate independent receipts and reset target state between jobs. Use the same workload values in both arms. Run a short integration pilot before the scored pass. Keep all scored rows including failures and unavailable routes.

1. **Form** • enter an order ID and press Review on the same local HTML. Require a matching server-side submission.
2. **Native edit** • fill a field in a disposable AppKit window and press Save. Require a matching receipt written by the app.
3. **Export** • obtain a ticket from the rendered form result and enter it into the native app. Require both receipts and an exact ticket match.

Bootstrap (process, MCP handshake, test app and isolated browser setup) is separate. Cold means first job after setup, not a cold OS or flushed global caches. Include all task RPCs, checks and navigation in elapsed time. Limit each job to 30 seconds and 16 tool calls. A failed preflight marks affected jobs unavailable. No trial retries or outlier deletion. Stop a live desktop run if the operator takes control. Keep interrupted output. A separate **FMU repeat read** starts after closing the tab, with an already learned read-only route. Exclude it from paired statistics.

## Eight independent observations

Use a dedicated frontmost AppKit window with local test input. Do not inspect other apps' text. Sample during each job and flush after completion. Detect pointer displacement over 1 display point (Core Graphics coordinates), lost key window or responder, a newly overlapping normal window above the sentinel, missing synthetic typing or unexpected key/click/scroll input in the sentinel, clipboard change count, active Space change, sentinel sheet or modal, and application activation change. Use events plus polling. Very brief changes can evade sampling. The typing probe is process-local, not a hardware keyboard. Unknown observations invalidate a background pass.

## Analysis

A full pass requires app-owned completion and eight measured, undisturbed signals. Report counts and Wilson 95% intervals by arm, task and temperature. Pair only matching seed/task/temperature rows. Report nearest-rank p50 and p95 on completed jobs with sample sizes, and retain elapsed time for failed attempts. Count text returned and cumulative input separately with o200k_base. At each tool turn, count serialized arguments plus prior returned text and prior arguments again. Exclude bootstrap schemas, protocol envelopes and any imagined system prompt. Do not infer billing. Show matched differences only when both jobs complete. Small samples are descriptive. Never equate permission failures with performance losses.
