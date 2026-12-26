---
name: website-to-cli
description: Turn any repeated or logged-in website into a zero-tab ~300 ms CLI command with fmu headlessify + fmu site, or run 171+ OpenCLI site adapters (HN, Bilibili, Reddit, XHS, V2EX, Linux.do) over FMU's existing MV3 extension.
license: MIT
---

# Website to CLI (`fmu headlessify`, `fmu site`, `fmu opencli`)

Graduate repeated browser tasks off DOM scraping into fast, zero-tab, structured JSON commands.

## 1. Check ready-made sites first (`fmu opencli` & `fmu site`)

- Check learned local adapters: `fmu site list` (stored secret-scrubbed in `~/.fmu/sites/`).
- Run 171+ popular site adapters (Hacker News, Bilibili, Reddit, XiaoHongShu, V2EX, Linux.do, Twitter/X) with zero extra extensions or daemons:
  - `fmu opencli list`
  - `fmu opencli hackernews top --limit 5`
  - `fmu opencli bilibili hot --limit 5`
  Public commands open `0` tabs; authenticated SPA commands open one background `"Agent"` tab and auto-close it.

## 2. Graduate any repeated website to a 0-tab CLI (`fmu headlessify`)

- Rank repeated high-cost hosts from local telemetry: `fmu headlessify suggest --days 14`
- Probe an endpoint across T1 direct HTTP (`curl_cffi`) -> T2 zero-tab Chrome MV3 service-worker `cua.fetch()` (real Chrome cookies/TLS, `0` tabs) -> T3 in-tab `tab.fetch()`:
  - `fmu headlessify probe https://linux.do/latest.json`
  - `fmu site linux-do latest --limit 5 --json`
- Capture a manual browser flow once and synthesize read-only actions: `fmu headlessify watch https://example.com`
- Import/export shareable YAML adapters: `fmu site import sites/linux.do.yaml` / `fmu site export linux-do -o linux-do.yaml`

## 3. Rules & write safety

- Read-only adapters auto-learn safely; banking, auth, and checkout hosts are skipped.
- Write actions default to dry-run preview and require explicit user confirmation before passing write confirmation.
- On `# headlessify_skill_suggest`, ask the user before scaffolding a skill with `fmu headlessify skill <domain>`.
- To report FMU adapter or CLI issues, draft via `report_issue` (or `fmu report-issue ... --json`) with `confirmedByUser: false`, confirm the draft with the user before submitting (`confirmedByUser: true`), and never include secrets, cookies, PII, or raw home paths.
