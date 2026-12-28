---
name: website-to-cli
description: Turn any repeated or logged-in website into a zero-tab ~300 ms CLI or MCP tool with Site2CLI x FMU (fmu learn, fmu site, fmu site mcp, fmu site heal), or run 171+ OpenCLI adapters over FMU's existing MV3 extension.
license: MIT
---

# Website to CLI (`fmu learn`, `fmu site`, `fmu opencli`)

Graduate repeated browser tasks off DOM scraping into fast, zero-tab, structured JSON commands and MCP tools.

## 1. Check ready-made sites first (`fmu site` & `fmu opencli`)

- Check local adapters: `fmu site list` (stored secret-scrubbed in `~/.fmu/sites/`).
- Search & install curated adapters (`linux-do`, `reddit-com`, `bilibili-api`, `poe-ninja`, `github-api`, etc.):
  - `fmu site search`
  - `fmu site install linux-do`
  - `fmu site linux-do latest --max-chars 16000 --json`
- Run 171+ popular OpenCLI adapters over FMU's MV3 relay with zero extra extensions or daemons:
  - `fmu opencli list`
  - `fmu opencli hackernews top --limit 5`

## 2. Compile, serve, and heal with Site2CLI x FMU

- Compile any JSON endpoint or recorded Chrome flow into a verified one-trace adapter (with endpoint fingerprint, pagination, and GraphQL `operationName`):
  - `fmu learn https://poe.ninja/poe2/api/data/index-state --json`
  - `fmu learn https://example.com --from-har capture.har --json`
- Tiers escalate automatically: **T1** direct `curl_cffi` HTTP (`0` tabs) -> **T2** zero-tab Chrome MV3 `cua.fetch()` (Chrome cookies/TLS, `0` tabs) -> **T3** warm background `"Agent"` `tab.fetch()` (in-page CSRF/Origin).
- Expose selected adapters to any MCP client: `fmu site mcp --sites linux-do,poe-ninja`
- Repair contract drift safely (shows contract diff + re-probe command and preserves the prior working adapter until replacement passes verification):
  - `fmu site heal linux-do latest --json`
- Import/export shareable YAML adapters: `fmu site import sites/linux.do.yaml` / `fmu site export linux-do -o linux-do.yaml`

## 3. Rules & write safety

- Read-only adapters auto-learn safely; banking, auth, and checkout hosts are skipped.
- Write actions default to dry-run preview and require explicit user confirmation before passing `--confirm-write`.
- No legacy per-site skill scaffolding is used; compile and maintain Site2CLI adapters directly via `fmu learn` and `fmu site heal`.
- To report FMU adapter or CLI issues, draft via `report_issue` (or `fmu report-issue ... --json`) with `confirmedByUser: false`, confirm the draft with the user before submitting (`confirmedByUser: true`), and never include secrets, cookies, PII, or raw home paths.
