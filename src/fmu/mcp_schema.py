# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tool description shared by the MCP server and runtime."""

MCP_TOOL_SCHEMA = {
    "annotations": {
        "title": "Faster Mac Use",
        "readOnlyHint": False,
        "destructiveHint": True,
        "openWorldHint": True,
    },
    "name": "cua",
    "description": (
        "Computer-Use Agent (cua): Background Chrome ('Agent' Tab Group), Windows UIA and macOS Accessibility control with multi-cursor isolation, stateful REPL (`code`), "
        "declarative `steps` batching, and `+/~/-` UID diffs. Zero focus/cursor theft. "
        "Pass `code` (`tab=cua.createBrowserTab('chrome',url); tab.click('@u1').waitFor('Confirmed')`, `cua.fetch(url)` for zero-tab logged-in Chrome fetch, `cua.runSite(site,action,args)` for headlessified sites, `cua.listTabs()`, `cua.listExtensions()`, `cua.setExtensionEnabled(name,enabled)`, `tab.text()`, or `app=cua.getApp('Calculator'); app.click('@a6')`), "
        "`{app|url, steps, agent}`, or `{parallel:[...]}`. "
        "Request Agent Autofill delivery='fmu'. Use tab.autofillLogin(envelope,targetOrigin=origin) or "
        "plan=tab.prepareAutofill(purpose,targetOrigin=origin) then tab.applyAutofill(plan,envelope).diff(). "
        "For authorized access use purpose='login' through 2FA, submit the matched login and resume without prompting. Confirm other submissions and payments. "
        "Each agent session gets its own Chrome tab group; pass `sessionLabel` (task/project name) to title it. "
        "Call `cua.closeMyTabs({keep:[...]})` or `{closeMyTabs:true}` ONLY when the task is completely finished with no pending login, checkout, or follow-up (closes only tabs this session opened). "
        "Use `tab.keep('reason')` / `{handoff:true}` to pin pending handoff tabs, `{ephemeral:true}` for short-lived lookups, `cua.listTabs({stale:true})` to inspect lifecycle state, and `cua.cleanupTabs()` / `cua.reopenClosedTab()` to sweep or undo."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "Use indented Python for loops and control flow. Run page JavaScript in tab.evalValue(...). tab.waitForValue(readOnlyJS, timeoutMs) returns the first value other than undefined. tab.requireWait(condition, timeoutMs) stops on failure. tab.id identifies any tab, tab.chromeTabId is numeric or None. app.snapshot() reads full AX, app.diff() returns changes; on # ax_blind canvas apps, use app.ocr() (if permitted) or ask the user before optional handoff to an exposed host computer-use tool or manual Skydive."},
            "agent": {"type": "string", "description": "Optional sub-agent cursor ID"},
            "sessionLabel": {"type": "string", "description": "Task label for the Chrome Agent tab group"},
            "timeout": {"type": "number", "description": "Total response window in seconds for long indirect waits, up to 180. Can extend the automatic window without changing the page condition deadline."},
            "closeMyTabs": {"type": ["boolean", "object"], "description": "Close tabs opened by this session when finished"},
            "closeAgentTabs": {"type": ["boolean", "object"]},
            "cleanupTabs": {"type": ["boolean", "object"], "description": "Run safe Park/Reap sweep ({dryRun, forceSafeReap, mode})"},
            "reopenClosedTab": {"type": ["boolean", "integer", "object"], "description": "Reopen a recently auto-reaped agent tab"},
            "closedTabs": {"type": ["boolean", "object"], "description": "List recently auto-reaped agent tabs"},
            "handoff": {"type": "boolean", "description": "Mark tab as human handoff (never auto-closed)"},
            "keepReason": {"type": "string", "description": "Reason for keeping a handoff tab open"},
            "ephemeral": {"type": "boolean", "description": "Mark tab as short-TTL ephemeral lookup"},
            "audio": {"type": "boolean", "description": "Allow tab audio (agent tabs auto-mute when audible by default)"},
            "keep": {"type": "array", "items": {"type": ["integer", "string"]}},
            "tabs": {"type": "array", "items": {"type": ["integer", "string"]}},
            "parallel": {"type": "array", "items": {"type": "object"}, "description": "Concurrent multi-cursor requests"},
            "surface": {"type": "string", "enum": ["web", "browser", "app"], "description": "Target surface ('web' or macOS 'app')"},
            "app": {"type": "string", "description": "macOS app name or bundle ID (e.g. 'Calculator')"},
            "window": {"type": "string"},
            "windowId": {"type": "integer"},
            "profile": {"type": "string", "description": "Target Chrome profile label/ID (or 'default') when multiple profiles are connected"},
            "chromeTabId": {"type": "integer", "minimum": 1, "description": "Run steps only on this Chrome tab. A conflicting session or closed tab fails."},
            "targetOrigin": {"type": "string", "description": "Expected form origin (scheme://host[:port]). Supply with chromeTabId for fills. Otherwise the tab's last observed origin is used. A mismatch stops the batch."},
            "url": {"type": "string", "description": "Target web URL"},
            "mode": {"type": "string", "enum": ["chrome", "extension", "headless"], "description": "Browser mode ('chrome' MV3 or 'headless')"},
            "requireExtension": {"type": "boolean"},
            "reuseExisting": {"type": "boolean"},
            "listTabs": {"type": ["boolean", "string", "object"]},
            "listExtensions": {"type": ["boolean", "string", "object"]},
            "setExtensionEnabled": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
                "required": ["enabled"],
            },
            "installExtension": {"type": ["string", "object"], "description": "Install/reload unpacked Chrome extension from absolute path"},
            "triggerExtensionAction": {"type": ["string", "object"], "description": "Trigger a Chrome extension toolbar action by id/name"},
            "bridgeStatus": {"type": "boolean"},
            "reloadExtension": {"type": ["boolean", "string", "object"], "description": "Reload FMU bridge (true) or another unpacked extension in place (id/name/path)"},
            "perfReport": {"type": ["boolean", "object"]},
            "statusBar": {"type": "boolean"},
            "liveView": {"type": "boolean"},
            "togglePreview": {"type": "boolean"},
            "menuOutline": {"type": "boolean"},
            "menuAction": {"type": "string"},
            "dumpUiSnapshots": {"type": "string"},
            "highlightWindow": {"type": "boolean"},
            "toggleZoom": {"type": "boolean"},
            "stop": {"type": "boolean"},
            "resume": {"type": "boolean"},
            "session": {"type": "string"},
            "query": {"type": "string"},
            "diff": {"type": "boolean"},
            "fullTable": {"type": "boolean"},
            "fullPage": {"type": "boolean"},
            "observe": {"type": "string", "enum": ["header", "verify", "diff", "article", "none"],
                        "description": "Use verify with expect for a one-line receipt, header for a compact result, none for quiet programmatic navigation/waits, or article for a clean Readability Markdown view."},
            "annotate": {"type": "array", "items": {"type": "object"},
                         "description": "app/tab.annotate(items) draws box, circle, arrow, step, label or card. Each item has kind, target {uid|selector|x,y,w,h|rx,ry}, optional text (omitted automatically when it duplicates the target's visible label), step, id, color, ttlMs (8000, 0 keeps)."},
            "clearAnnotations": {"type": ["boolean", "array"], "items": {"type": "string"},
                                 "description": "true clears all marks, or pass IDs. app/tab.clearAnnotations(ids=None)."},
            "dryRun": {"type": "boolean", "description": "Preview steps on an open tab or running app without executing. app/tab.dryRun(steps) or chain .click(...).dryRun()."},
            "guide": {"type": "array", "items": {"type": "object"},
                      "description": "Numbered steps with optional captions, e.g. cua.guide(tab, steps=[{'target':'@u1','caption':'Choose a date'}]). Captions matching a target's visible label render as a compact number badge only."},
            "ttlMs": {"type": "integer", "minimum": 0, "description": "Guide and dryRun preview lifetime in milliseconds. Default 8000, 0 keeps until cleared."},
            "includeInCapture": {"type": "boolean", "description": "Include these native marks in app screenshots."},
            "abortOnModal": {"type": "boolean", "default": True,
                             "description": "Stop a batch before acting outside a newly opened modal."},
            "expect": {"type": "object", "description": "Check all conditions together after the batch or on a step. A mismatch stops subsequent steps.",
                       "properties": {
                           "text": {"type": "string"}, "selector": {"type": "string"},
                           "urlContains": {"type": "string"}, "js": {"type": "string"},
                           "axLabel": {"type": "string"}, "ocrText": {"type": "string"},
                           "visualChange": {"const": True}, "timeoutMs": {"type": "integer", "minimum": 0},
                       }},
            "ocr": {"type": "boolean", "description": "Read native window text after the batch."},
            "ocrMode": {"type": "string", "enum": ["auto", "delta", "full"], "default": "auto",
                        "description": "Native OCR can return compact changes. Use full for all labels."},
            "steps": {"type": "array", "items": {"type": "object"}, "description": "Batched UI steps ({op, uid|target|selector, value}). Native waitForVisualChange(timeoutMs, clip, minChangedPx) and waitForVisualQuiet(quietMs, timeoutMs, clip) use window-relative {x,y,w,h} points. Native ocr accepts clip and ocrMode. In structured web steps only, set required:true on waitFor to stop later steps on failure."},
            "reset": {"type": "boolean"},
        },
    },
}

REPORT_ISSUE_TOOL_SCHEMA = {
    "annotations": {
        "title": "Report Faster Mac Use Issue",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
    "name": "report_issue",
    "description": (
        "Draft or submit a local-first GitHub issue for Faster Mac Use (zero cloud phone-home). "
        "Two-step confirmation: call first with confirmedByUser=false (default) to receive a sanitized draft and prefilled GitHub issue URL, "
        "review it with the user, and only re-call with confirmedByUser=true after explicit user confirmation (submits via authenticated local `gh` CLI or returns the prefilled GitHub URL). "
        "Never include secrets, tokens, cookies, emails, phone numbers, SSNs, card numbers, or raw home directory paths."
    ),
    "inputSchema": {
        "type": "object",
        "required": ["category", "title", "description"],
        "additionalProperties": False,
        "properties": {
            "category": {
                "type": "string",
                "enum": [
                    "bug",
                    "wrong_behavior",
                    "missing_feature",
                    "compatibility",
                    "docs",
                    "other",
                ],
                "description": "Issue category used as a GitHub label alongside agent-report.",
            },
            "title": {
                "type": "string",
                "minLength": 3,
                "maxLength": 160,
                "description": "Concise single-line issue title (3-160 chars; no secrets, PII, or raw home paths).",
            },
            "description": {
                "type": "string",
                "minLength": 10,
                "maxLength": 4000,
                "description": "Detailed reproduction steps and expected vs actual behavior (10-4000 chars; no secrets, PII, or raw home paths).",
            },
            "toolName": {
                "type": "string",
                "maxLength": 80,
                "description": "Optional FMU tool or CLI subcommand name (e.g. 'cua', 'fmu opencli', 'fmu doctor').",
            },
            "version": {
                "type": "string",
                "maxLength": 40,
                "description": "Optional FMU version string (auto-populated from installed version if omitted).",
            },
            "redactedDiagnostics": {
                "type": "string",
                "maxLength": 2000,
                "description": "Optional pre-redacted diagnostics (<=2000 chars; auto-populated with sanitized OS/version/doctor info using ~/ if omitted). Never pass raw home paths or secrets.",
            },
            "confirmedByUser": {
                "type": "boolean",
                "default": False,
                "description": "False (default) returns a sanitized draft and prefilled GitHub URL without submitting. Set true only after the user explicitly confirms the draft.",
            },
        },
    },
}

SITE_LIST_TOOL_SCHEMA = {
    "annotations": {
        "title": "List Site2CLI adapters",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    "name": "site_list",
    "description": (
        "List installed zero-tab Site2CLI adapters (compact summary by default; pass signatures=true for 1-line "
        "signatures or full=true for full YAML specs). If empty, run `fmu site install --pack starter` once to "
        "install the 16-site starter registry offline from the wheel."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "sites": {"type": "array", "items": {"type": "string"}, "description": "Filter by exact site slug or domain."},
            "signatures": {"type": "boolean", "description": "Return compact 1-line TS-style action signatures instead of site summaries."},
            "query": {"type": "string", "description": "Case-insensitive substring filter over site slug, domain, and action names/descriptions."},
            "curated_only": {"type": "boolean", "description": "Exclude auto-learned adapters (auto_learned: true)."},
            "limit": {"type": "integer", "minimum": 1, "description": "Maximum number of adapters or signatures to return."},
            "full": {"type": "boolean", "default": False, "description": "Return full raw adapter specs instead of compact summaries."},
        },
    },
}

SITE_CALL_TOOL_SCHEMA = {
    "annotations": {
        "title": "Call a Site2CLI action",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
    "name": "site_call",
    "description": (
        "Call a read-only Site2CLI action with 0 browser tabs and 0 stored cookies (auto-selects a verified GET/GraphQL read "
        "action when action is omitted). Prefer this over opening a tab for any site returned by site_list."
    ),
    "inputSchema": {
        "type": "object",
        "required": ["site"],
        "properties": {
            "site": {"type": "string"},
            "action": {"type": "string"},
            "args": {"type": "object"},
            "pages": {"type": "integer", "minimum": 1},
            "max_chars": {"type": "integer", "minimum": 0, "maximum": 1000000},
            "raw": {"type": "boolean", "description": "Return full raw response without field projection (untruncated by default when max_chars is omitted or 0)."},
            "max_age_ms": {"type": "integer", "minimum": 0},
            "changes_only": {"type": "boolean"},
            "watch_id": {"type": "string"},
        },
    },
}

SITE_RESULT_TOOL_SCHEMA = {
    "annotations": {
        "title": "Query a sealed Site2CLI resultId",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    "name": "site_result",
    "description": (
        "Filter, sort, project, run `--jq`, or format a truncated Site2CLI resultId with zero extra network calls."
    ),
    "inputSchema": {
        "type": "object",
        "required": ["result_id"],
        "properties": {
            "result_id": {"type": "string"},
            "where": {"type": "string"},
            "sort": {"type": "string"},
            "fields": {"type": "string"},
            "jq": {"type": "string"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1},
            "format": {"type": "string", "enum": ["json", "jsonl", "csv", "tsv"]},
        },
    },
}

SITE_PROGRAM_TOOL_SCHEMA = {
    "annotations": {
        "title": "Run sandboxed multi-read Site2CLI program",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
    "name": "site_program",
    "description": (
        "Execute a sandboxed multi-read orchestration script (zero OS/net/import access; exposes call/batch/each) "
        "or a saved kept-program name to aggregate up to 200 reads into one compact result."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "code": {"type": "string"},
            "name": {"type": "string"},
            "keep": {"type": "string"},
            "max_calls": {"type": "integer", "minimum": 1, "maximum": 200},
        },
    },
}

SITE_BATCH_TOOL_SCHEMA = {
    "annotations": {
        "title": "Run bounded batch or param fan-out Site2CLI reads",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
    "name": "site_batch",
    "description": (
        "Run up to 200 read-only Site2CLI calls concurrently (`calls`), or fan 1 action over N values (`site`, `action`, `each`, `values`)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "calls": {"type": "array", "items": {"type": "object"}},
            "site": {"type": "string"},
            "action": {"type": "string"},
            "each": {"type": "string"},
            "values": {"type": "array"},
            "args": {"type": "object"},
            "concurrency": {"type": "integer", "minimum": 1, "maximum": 6},
        },
    },
}

MCP_TOOLS = [
    MCP_TOOL_SCHEMA,
    SITE_LIST_TOOL_SCHEMA,
    SITE_CALL_TOOL_SCHEMA,
    SITE_RESULT_TOOL_SCHEMA,
    SITE_PROGRAM_TOOL_SCHEMA,
    SITE_BATCH_TOOL_SCHEMA,
    REPORT_ISSUE_TOOL_SCHEMA,
]
