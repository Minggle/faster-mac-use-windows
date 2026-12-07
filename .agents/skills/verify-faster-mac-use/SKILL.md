---
name: verify-faster-mac-use
description: "End-to-end verification for Faster Mac Use (fmu CLI, stdio MCP server, headless browser engine, and native macOS AX helper). Use whenever proving behavior changes in faster-mac-use."
disable-model-invocation: true
triggers: [user]
---

# Verify Faster Mac Use

## Launch

Isolate socket and telemetry logs in a scratch directory so verification never touches the user's live daemon or Chrome session:

```bash
export FMU_EVIDENCE="${TMPDIR:-/tmp}/verify-fmu-evidence-$(date +%s)"
export FMU_SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/verify-fmu-scratch.XXXXXX")"
mkdir -p "$FMU_EVIDENCE"
export FMU_RUNTIME_SOCK="$FMU_SCRATCH/fmu.sock"
export FMU_LOG_DIR="$FMU_SCRATCH/logs"
export DISABLE_AUTOUPDATER=1
```

Confirm local checkout binary works without mutating global installs: `./bin/fmu --version`.

## Doctor

```bash
./bin/fmu --version > "$FMU_EVIDENCE/version.txt"
./bin/fmu --status --json > "$FMU_EVIDENCE/status.json"
python3 tests/test_fmu.py > "$FMU_EVIDENCE/unit-tests.txt" 2>&1
```
Verify exit code `0` and `"Based on Faster Mac Use"` attribution in `--version` / MCP `serverInfo`.

## Drive

- **MCP stdio protocol:** Send `server/discover` (must return JSON-RPC `-32601` so Antigravity never stalls), `initialize`, and `tools/list` to `./bin/fmu mcp`.
- **Headless browser tab:** Start a local temp Python HTTP server (`127.0.0.1` ephemeral port) serving a deterministic HTML fixture, drive it via `./bin/fmu` (`createBrowserTab("headless", url)` -> `click` -> `evalValue` -> `close()`), and assert DOM state transition.
- **Native AX binary (macOS):** Verify `./bin/fmu-ax` executes cleanly without hanging or stealing focus.
- **Site adapters & replay:** Run `./bin/fmu site list` and verify replay/telemetry output in `$FMU_LOG_DIR`.

See [features/README.md](features/README.md) for detailed per-feature checks.

## Evidence

Keep all proof files in `$FMU_EVIDENCE/`:
- `version.txt`, `status.json`
- `mcp-handshake.jsonl` (proving `-32601` on `server/discover` + valid `initialize` & `tools/list`)
- `headless-drive.txt` (real click + DOM state change + tab closed)
- `unit-tests.txt`

## Cleanup

```bash
./bin/fmu --shutdown 2>/dev/null || true
[ -n "${FMU_FIXTURE_PID:-}" ] && kill "$FMU_FIXTURE_PID" 2>/dev/null || true
rm -rf "$FMU_SCRATCH"
ls -la "$FMU_EVIDENCE"
```
Confirm `$FMU_EVIDENCE` survives teardown and zero stray daemon socket remains.
