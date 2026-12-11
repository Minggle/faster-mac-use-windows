# Native macOS AX Helper & Daemon Status

## Sub-features
- Compiled Swift helper (`bin/fmu-ax`)
- Non-destructive `--status --json` & `--cleanup-tabs --dry-run`

## How to get to it (user POV)
A user or agent checks whether the macOS accessibility helper and FMU daemon are healthy and inspects stale tabs without closing them.

## Driving it with `./bin/fmu`
```bash
./bin/fmu --status --json > "$FMU_EVIDENCE/status.json"
./bin/fmu --cleanup-tabs --dry-run > "$FMU_EVIDENCE/cleanup-dry-run.txt"
```
Verify: `status.json` parses as valid JSON; `cleanup-dry-run.txt` exits `0` without mutating user Chrome tabs.

## Gotchas
- After editing `src/fmu/native/fmu_ax.swift`, recompile `bin/fmu-ax` before running verification.
