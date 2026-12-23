# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Installer for the bundled browser-routing skill, Antigravity plugin, and Agent Autofill bundle."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path
import shutil
import sys
from typing import Any

BUNDLE_ROOT = Path(__file__).resolve().parent / "bundle"
SKILL_SOURCE = BUNDLE_ROOT / "skills" / "browser-routing" / "SKILL.md"
ANTIGRAVITY_SOURCE = BUNDLE_ROOT / "antigravity"

AUTOFILL_ANTIGRAVITY_PLUGIN: dict[str, Any] = {
    "name": "agent-autofill",
    "displayName": "Agent Autofill + Form Memory",
    "version": "0.2.3",
    "description": "Local-first Keychain-encrypted autofill and form-memory broker for AI agents, paired with Faster Mac Use.",
    "author": {"name": "lifan-builds", "url": "https://github.com/lifan-builds"},
    "homepage": "https://clifan.com/agent-autofill/",
    "repository": "https://github.com/lifan-builds/agent-autofill",
    "suggestedPrompts": [
        "Seed Agent Autofill from my Chrome Default profile and review Home vs Work address bundles",
        "Match this form's fields with tab.prepareAutofill() and pause before submitting",
        "Show what profile fields, logins, and sources are currently configured in Agent Autofill",
    ],
}

AUTOFILL_ANTIGRAVITY_RULE = """# Agent Autofill + Form Memory

Use the local `agent-autofill` MCP broker alongside `faster-mac-use` whenever a task needs saved personal profile fields, addresses, logins, payment cards, or email/Messages 2FA verification codes:

1. Extract form metadata in 1 turn via `tab.prepareAutofill(purpose)` (or `fmu autofill-plan`) and pass `match_form_fields_args` to `match_form_fields` (`@uid` preserved on every row) — never pass raw form values.
2. Request only approved fields needed for the current `target_origin` and `purpose` (`request_profile_fields`, `request_credential`, or `match_financial_records` -> `request_financial_fields`), and fetch 2FA codes via `request_messages_auth_code` or `request_auth_code_for_recipient`.
3. The default Core MCP profile exposes `write_records` directly. For operations missing from the direct tool list, such as `match_financial_records`, `request_financial_fields`, `record_form_mapping_feedback`, or `generate_and_store_password`, use `autofill_tools`. Start with `{"action":"list"}`, then `{"action":"describe","name":"<operation>"}`. After the same grants and confirmation checks, use `{"action":"call","name":"<operation>","arguments":{...}}` with only schema-valid, approved, scoped arguments. The `--profile full` option exposes all operations directly.
4. Batch-fill matched controls with `tab.applyAutofill(matchedRows, values).diff()` without clicking submit.
5. Always pause for explicit user confirmation before any external form submission, account change, or payment (routine saved sign-in excepted).
"""

AUTOFILL_FORM_MEMORY_SKILL = """---
name: agent-autofill
description: "Suggest and retrieve reusable Agent Autofill records while preparing or reviewing a form, then let the acting agent complete and submit it through its browser after the required confirmation gate. Do not use for unrelated email search, account administration, or generic profile writing."
triggers: [user]
---

# Agent Autofill form memory

Prepare, fill, and gate external form submissions using Agent Autofill's local metadata and scoped reads alongside `faster-mac-use`.

The default Core profile includes `autofill_tools` for operations missing from the direct MCP tool list. Use `{"action":"list"}` to list operations and `{"action":"describe","name":"<operation>"}` to inspect a schema. After the same grants and confirmation checks, use `{"action":"call","name":"<operation>","arguments":{...}}` with only schema-valid, approved, scoped arguments. The `--profile full` option exposes all operations directly.

## 1. Atomic form-field preflight & retrieval

1. **1-turn metadata extraction:** Call `const plan = await tab.prepareAutofill(purpose)` (or `fmu autofill-plan`) to extract value-free field descriptors + `@uid`s (`plan.match_form_fields_args`), `otp_handoff`, `credential_handoff`, `financial_handoff`, and `submit_controls` without multi-turn DOM inspection.
2. **Vault match & scoped read:** Pass `plan.match_form_fields_args` to `match_form_fields` (which preserves `uid: "@uN"` on every returned row). Pick the clearest `group_id` from `candidate_rows` without mixing address groups, then call `request_profile_fields(field_ids=..., target_origin=..., purpose=..., group_id=...)`.
3. **Logins, cards & 2FA OTPs:** Route saved logins through `match_credentials` -> `request_credential`, signup/password-change credentials through `generate_and_store_password` or `write_records` (via `autofill_tools` if not direct), `financial` rows through `match_financial_records` -> `request_financial_fields` (via `autofill_tools` if not direct), and `otp_handoff` fields through `request_messages_auth_code` (zero-FDA Mac Messages AX) or `request_auth_code_for_recipient`.
4. **Preparation fill:** Call `tab.applyAutofill(matchedRows, values).diff()` to fill matched `@uid` controls in one batch. Never save passwords, payment numbers, or OTPs into ordinary profile records.

## 2. Missing fields & learned mappings

- Ask once for missing ordinary fields offering **use once**, **save to Agent Autofill** (`write_records` with `confirmed: true`, via `autofill_tools` if not direct), or **skip**.
- When the user chooses to remember a mapping for a site/purpose, call `record_form_mapping_feedback` with `confirmed: true` (via `autofill_tools` if not direct; stores IDs and scope only, never values).

## 3. External submission gate

- **Routine saved sign-in:** Authorized by the user's task — submit without an extra prompt.
- **All other forms:** Stop immediately before clicking `plan.confirmation_gate.must_confirm_before_click` and display exact `target_origin`, `purpose`, selected field names, masked credential/financial summary, and side effect. Financial forms always require explicit confirmation.
"""


def _copy_file(src: Path, dst: Path, dry_run: bool) -> str:
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    return str(dst)


def _write_text_if_missing(text: str, dst: Path, dry_run: bool) -> str | None:
    if dst.exists():
        return None
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")
    return str(dst)


def _write_json(payload: dict[str, Any], dst: Path, dry_run: bool) -> str:
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return str(dst)


def _build_fmu_server_entry(use_installed_bin: bool) -> dict[str, Any]:
    # A desktop MCP host need not inherit the activated virtualenv's PATH.
    # Windows preview installs must also not silently launch the upstream package.
    if use_installed_bin or sys.platform == "win32":
        executable = Path(sys.executable).absolute()
        candidates = [executable.parent / ("fmu.exe" if sys.platform == "win32" else "fmu")]
        if sys.platform == "win32":
            candidates.append(executable.parent / "Scripts" / "fmu.exe")
        installed = next((path for path in candidates if path.is_file()), None)
        return {
            "command": str(installed or executable),
            "args": ["mcp"] if installed else ["-m", "fmu", "mcp"],
        }
    cfg = json.loads((ANTIGRAVITY_SOURCE / "mcp_config.json").read_text(encoding="utf-8"))
    return dict(cfg["mcpServers"]["faster-mac-use"])


def _build_mcp_config(use_installed_bin: bool) -> dict[str, Any]:
    return {"mcpServers": {"faster-mac-use": _build_fmu_server_entry(use_installed_bin)}}


def _build_autofill_server_entry(
    service: str,
    use_installed_bin: bool,
    *,
    has_server_bin: bool,
) -> dict[str, Any]:
    if use_installed_bin and has_server_bin:
        return {"command": "agent-autofill-server", "args": ["--service", service]}
    return {
        "command": "uvx",
        "args": ["--from", "agent-autofill", "agent-autofill-server", "--service", service],
    }


def _merge_mcp_servers_file(
    dst: Path,
    servers: dict[str, dict[str, Any]],
    *,
    dry_run: bool,
    preserve_existing_servers: set[str] | None = None,
) -> tuple[str, bool]:
    """Merge server entries into a JSON MCP config without clobbering existing servers/keys."""
    preserve = preserve_existing_servers or set()
    existing_doc: dict[str, Any] = {}
    if dst.is_file():
        raw = dst.read_text(encoding="utf-8").strip()
        if raw:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError(f"Expected JSON object in {dst}")
            existing_doc = dict(parsed)

    mcp_servers = existing_doc.get("mcpServers")
    if not isinstance(mcp_servers, dict):
        mcp_servers = {}
    else:
        mcp_servers = dict(mcp_servers)

    changed = not dst.is_file()
    for name, entry in servers.items():
        if name in mcp_servers and name in preserve:
            continue
        if mcp_servers.get(name) != entry:
            mcp_servers[name] = entry
            changed = True

    existing_doc["mcpServers"] = mcp_servers
    if changed and not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(existing_doc, indent=2) + "\n", encoding="utf-8")
    return str(dst), changed


def _has_existing_mcp_server(dst: Path, server_name: str) -> bool:
    if not dst.is_file():
        return False
    try:
        parsed = json.loads(dst.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(parsed, dict):
        return False
    servers = parsed.get("mcpServers")
    return isinstance(servers, dict) and server_name in servers


def _is_installed_fmu_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    cmd = entry.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return False
    return Path(cmd.strip()).name.lower() not in ("uvx", "npx")


def _existing_fmu_mcp_entry(dst: Path) -> dict[str, Any] | None:
    if not dst.is_file():
        return None
    try:
        parsed = json.loads(dst.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    servers = parsed.get("mcpServers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get("faster-mac-use")
    return dict(entry) if isinstance(entry, dict) else None


def _running_from_installed_fmu_bin(
    argv0: str | None = None,
    executable: str | None = None,
) -> bool:
    raw_argv0 = sys.argv[0] if argv0 is None else argv0
    raw_exe = sys.executable if executable is None else executable
    if not raw_argv0:
        return False
    try:
        argv_path = Path(raw_argv0).expanduser()
    except (OSError, ValueError):
        return False
    if argv_path.name != "fmu" or not argv_path.is_file():
        return False
    for candidate in (argv_path, Path(raw_exe) if raw_exe else None):
        if candidate is None:
            continue
        try:
            resolved = str(candidate.resolve())
        except OSError:
            resolved = str(candidate)
        if any(tok in resolved for tok in ("/uv/archive-v", "/uv/cache/", "/.cache/uv/", "/Caches/uv/")):
            return False
    return True


def install_antigravity_plugin(
    home: Path,
    dry_run: bool = False,
    use_installed_bin: bool = False,
    installing_shared: bool = False,
) -> list[str]:
    plugin_dir = home / ".gemini" / "config" / "plugins" / "faster-mac-use"
    mcp_dst = plugin_dir / "mcp_config.json"
    existing_entry = _existing_fmu_mcp_entry(mcp_dst)
    if _is_installed_fmu_entry(existing_entry):
        mcp_payload = {"mcpServers": {"faster-mac-use": existing_entry}}
    else:
        mcp_payload = _build_mcp_config(use_installed_bin)
    written = [
        _copy_file(ANTIGRAVITY_SOURCE / "plugin.json", plugin_dir / "plugin.json", dry_run),
        _write_json(mcp_payload, mcp_dst, dry_run),
        _copy_file(ANTIGRAVITY_SOURCE / "rules" / "AGENTS.md", plugin_dir / "rules" / "AGENTS.md", dry_run),
        _copy_file(ANTIGRAVITY_SOURCE / "assets" / "logo.svg", plugin_dir / "assets" / "logo.svg", dry_run),
    ]
    gemini = home / ".gemini" / "skills"
    shared = home / ".agents" / "skills"
    gemini_has_skill = (gemini / "browser-routing").exists() or (gemini / "browser-routing" / "SKILL.md").is_file()
    shared_covers_gemini = gemini.resolve() == shared.resolve() and (
        installing_shared or (shared / "browser-routing" / "SKILL.md").is_file()
    )
    if not gemini_has_skill and not shared_covers_gemini:
        written.append(install_skill(plugin_dir / "skills", dry_run))
    return written


def install_autofill_skill_if_missing(dest_root: Path, dry_run: bool = False) -> str | None:
    return _write_text_if_missing(
        AUTOFILL_FORM_MEMORY_SKILL,
        dest_root / "agent-autofill" / "SKILL.md",
        dry_run,
    )


def install_antigravity_autofill_plugin(
    home: Path,
    *,
    dry_run: bool = False,
    use_installed_bin: bool = False,
    has_server_bin: bool = False,
) -> tuple[list[str], str]:
    global_mcp = home / ".gemini" / "config" / "mcp_config.json"
    plugin_dir = home / ".gemini" / "config" / "plugins" / "agent-autofill"
    if _has_existing_mcp_server(global_mcp, "agent-autofill") and not plugin_dir.exists():
        return (
            [],
            f"Verified existing agent-autofill MCP entry in {global_mcp} (preserved without duplication).",
        )

    written: list[str] = []
    p_json = plugin_dir / "plugin.json"
    if not p_json.exists():
        written.append(_write_json(AUTOFILL_ANTIGRAVITY_PLUGIN, p_json, dry_run))

    entry = _build_autofill_server_entry(
        "antigravity",
        use_installed_bin,
        has_server_bin=has_server_bin,
    )
    mcp_path, mcp_changed = _merge_mcp_servers_file(
        plugin_dir / "mcp_config.json",
        {"agent-autofill": entry},
        dry_run=dry_run,
        preserve_existing_servers={"agent-autofill"},
    )
    if mcp_changed:
        written.append(mcp_path)

    rule_written = _write_text_if_missing(
        AUTOFILL_ANTIGRAVITY_RULE,
        plugin_dir / "rules" / "AGENTS.md",
        dry_run,
    )
    if rule_written:
        written.append(rule_written)

    skill_written = install_autofill_skill_if_missing(plugin_dir / "skills", dry_run=dry_run)
    if skill_written:
        written.append(skill_written)

    if dry_run:
        note = f"Would wire Agent Autofill Antigravity plugin in {plugin_dir}/."
    elif written:
        note = f"Agent Autofill Antigravity plugin ready ({plugin_dir}/)."
    else:
        note = f"Verified existing Agent Autofill Antigravity plugin ({plugin_dir}/) without clobbering."
    return written, note


def install_skill(dest_root: Path, dry_run: bool = False) -> str:
    return _copy_file(SKILL_SOURCE, dest_root / "browser-routing" / "SKILL.md", dry_run)


def _build_dsh_entry(use_installed_bin: bool) -> str:
    if use_installed_bin:
        cmd_block = '        command: "fmu"\n        args: [ "mcp" ]'
    else:
        cmd_block = '        command: "uvx"\n        args: [ "faster-mac-use", "mcp" ]'
    return (
        "- insert:\n"
        "    - id: mcp-faster-mac-use\n"
        '      name: "@deepseek-ai/dsh-mcp-client"\n'
        "      config:\n"
        '        serverName: "faster-mac-use"\n'
        '        transport: "stdio"\n'
        f"{cmd_block}\n"
        "        startupTimeoutMs: 120000\n"
    )


def _build_dsh_autofill_entry(use_installed_bin: bool, *, has_server_bin: bool) -> str:
    if use_installed_bin and has_server_bin:
        cmd_block = '        command: "agent-autofill-server"\n        args: [ "--service", "dsh" ]'
    else:
        cmd_block = (
            '        command: "uvx"\n'
            '        args: [ "--from", "agent-autofill", "agent-autofill-server", "--service", "dsh" ]'
        )
    return (
        "- insert:\n"
        "    - id: mcp-agent-autofill\n"
        '      name: "@deepseek-ai/dsh-mcp-client"\n'
        "      config:\n"
        '        serverName: "agent-autofill"\n'
        '        transport: "stdio"\n'
        f"{cmd_block}\n"
        "        startupTimeoutMs: 120000\n"
    )


def install_dsh_config(
    home: Path,
    dry_run: bool = False,
    use_installed_bin: bool = False,
    *,
    with_autofill: bool = False,
    has_autofill_server: bool = False,
) -> str:
    patch_file = home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    if dry_run:
        return str(patch_file)
    patch_file.parent.mkdir(parents=True, exist_ok=True)
    existing = patch_file.read_text(encoding="utf-8") if patch_file.exists() else ""
    has_fmu = (
        "mcp-faster-mac-use" in existing
        or 'serverName: "faster-mac-use"' in existing
        or "serverName: faster-mac-use" in existing
    )
    has_af = (
        "mcp-agent-autofill" in existing
        or 'serverName: "agent-autofill"' in existing
        or "serverName: agent-autofill" in existing
    )
    entries_to_add: list[str] = []
    if not has_fmu:
        entries_to_add.append(_build_dsh_entry(use_installed_bin))
    if with_autofill and not has_af:
        entries_to_add.append(
            _build_dsh_autofill_entry(use_installed_bin, has_server_bin=has_autofill_server)
        )
    if not entries_to_add:
        return str(patch_file)
    kept_lines = [ln for ln in existing.splitlines() if ln.strip() != "[]"]
    prefix = "\n".join(kept_lines).rstrip()
    joined = "\n".join(e.rstrip() for e in entries_to_add) + "\n"
    new_text = f"{prefix}\n\n{joined}" if prefix else joined
    patch_file.write_text(new_text, encoding="utf-8")
    return str(patch_file)


def run_setup(
    argv: list[str],
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> int:
    parser = argparse.ArgumentParser(
        prog="fmu setup",
        description="Install the bundled browser-routing skill, Antigravity plugin, and optional Agent Autofill bundle.",
    )
    parser.add_argument("--extension", action="store_true", help="Copy the Chrome bridge to ~/.fmu/extension")
    parser.add_argument("--antigravity", action="store_true", help="Install the Antigravity plugin (MCP + browser-routing skill + routing rule)")
    parser.add_argument("--claude", action="store_true", help="Install browser-routing into ~/.claude/skills/")
    parser.add_argument("--codex", action="store_true", help="Install browser-routing into ~/.codex/skills/")
    parser.add_argument("--cursor", action="store_true", help="Install browser-routing into ~/.cursor/skills/")
    parser.add_argument("--dsh", action="store_true", help="Install shared browser-routing skill and register MCP in ~/.dsh/profiles/desktop/cordis.patch.yml")
    parser.add_argument("--skill-only", action="store_true", help="Install only the shared ~/.agents/skills/ skill(s)")
    parser.add_argument("--all", action="store_true", help="Install shared skill plus Antigravity, Claude Code, Codex, Cursor, and DeepSeek Harness targets when present")
    parser.add_argument(
        "--with-autofill",
        action="store_true",
        help="Wire Agent Autofill ('Agent Hands + Vault' bundle: MCP config + form-memory guidance) alongside faster-mac-use without clobbering existing config",
    )
    parser.add_argument(
        "--mcp-config",
        type=Path,
        default=None,
        help="Merge faster-mac-use (and agent-autofill with --with-autofill) into an explicit MCP JSON config file",
    )
    parser.add_argument("--use-installed-bin", action="store_true", help="Use the current Python environment's absolute FMU command (default on Windows) or installed binaries")
    parser.add_argument(
        "--captcha-vision",
        action="store_true",
        help="Install free local reCAPTCHA image-grid solving (isolated ~/.fmu/captcha-vision venv, ~1.2 GB with YOLO models)",
    )
    parser.add_argument(
        "--captcha-solver",
        metavar="PROVIDER",
        choices=("capsolver", "2captcha", "anticaptcha", "capmonster"),
        help="Save a paid CAPTCHA solver key (prompted, or read from stdin) after validating it with the provider",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show target paths without writing files")
    parser.add_argument("--home", type=Path, default=None, help="Override home directory (useful for testing)")
    args = parser.parse_args(argv)

    if args.captcha_solver:
        if args.dry_run:
            print(f"Would validate the {args.captcha_solver} API key and save it to ~/.fmu/captcha_solver.json")
            return 0

        import getpass

        from .captcha_solver import CaptchaSolverError, configure_solver

        key = getpass.getpass(f"{args.captcha_solver} API key: ") if sys.stdin.isatty() else sys.stdin.readline()
        try:
            balance = configure_solver(args.captcha_solver, key)
        except CaptchaSolverError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"ready: {args.captcha_solver} key saved to ~/.fmu/captcha_solver.json (balance ${balance:.2f})")
        return 0

    if args.captcha_vision:
        from .captcha_vision import install_captcha_vision

        for line in install_captcha_vision(dry_run=args.dry_run):
            print(("would run: " if args.dry_run else "ready: ") + line)
        return 0

    home = (args.home or Path.home()).expanduser().resolve()
    targets_selected = any((args.antigravity, args.claude, args.codex, args.cursor, args.dsh, args.all))
    if args.skill_only and (targets_selected or args.mcp_config is not None):
        parser.error("--skill-only cannot be combined with --all, --mcp-config, or an agent target")
    explicit = args.extension or args.skill_only or targets_selected or (args.mcp_config is not None)

    do_antigravity = args.antigravity or (args.all and (home / ".gemini").exists()) or (not explicit and (home / ".gemini").exists())
    do_claude = args.claude or ((args.all or not explicit) and (home / ".claude").exists())
    do_codex = args.codex or ((args.all or not explicit) and (home / ".codex").exists())
    do_cursor = args.cursor or ((args.all or not explicit) and (home / ".cursor").exists())
    do_dsh = args.dsh or ((args.all or not explicit) and (home / ".dsh").exists())
    do_shared = args.skill_only or args.dsh or args.all or not explicit

    has_autofill_server = bool(which_fn("agent-autofill-server"))
    has_autofill_cli = bool(which_fn("agent-autofill"))
    has_uvx = bool(which_fn("uvx"))

    written: list[str] = []
    notes: list[str] = []

    if args.extension or args.all or not explicit:
        from fmu.onboarding import copy_extension

        written.append(str(copy_extension(home, dry_run=args.dry_run)))
        notes.append("For logged-in Chrome, run fmu extension install.")

    if do_shared:
        written.append(install_skill(home / ".agents" / "skills", dry_run=args.dry_run))
        if args.with_autofill:
            af_shared = install_autofill_skill_if_missing(home / ".agents" / "skills", dry_run=args.dry_run)
            if af_shared:
                written.append(af_shared)

    use_installed_bin = args.use_installed_bin or _running_from_installed_fmu_bin()

    if do_antigravity:
        written.extend(
            install_antigravity_plugin(home, dry_run=args.dry_run, use_installed_bin=use_installed_bin,
                                       installing_shared=do_shared)
        )
        plugin_dir = home / ".gemini" / "config" / "plugins" / "faster-mac-use"
        if args.dry_run:
            notes.append(f"Would install Antigravity plugin to {plugin_dir}/.")
        else:
            notes.append(
                f"Antigravity plugin ready ({plugin_dir}/): loads automatically on the next turn without editing config.json."
            )
        if args.with_autofill:
            af_written, af_note = install_antigravity_autofill_plugin(
                home,
                dry_run=args.dry_run,
                use_installed_bin=use_installed_bin,
                has_server_bin=has_autofill_server,
            )
            written.extend(af_written)
            notes.append(af_note)

    if do_claude:
        written.append(install_skill(home / ".claude" / "skills", dry_run=args.dry_run))
        notes.append("Claude Code MCP: claude mcp add faster-mac-use -- uvx faster-mac-use mcp")
        if args.with_autofill:
            af_claude = install_autofill_skill_if_missing(home / ".claude" / "skills", dry_run=args.dry_run)
            if af_claude:
                written.append(af_claude)
            af_cmd = (
                "agent-autofill-server --service claude"
                if (args.use_installed_bin and has_autofill_server)
                else "uvx --from agent-autofill agent-autofill-server --service claude"
            )
            notes.append(f"Claude Code Autofill MCP: claude mcp add agent-autofill -- {af_cmd}")

    if do_codex:
        written.append(install_skill(home / ".codex" / "skills", dry_run=args.dry_run))
        notes.append("Codex MCP: codex mcp add faster-mac-use -- uvx faster-mac-use mcp")
        if args.with_autofill:
            af_codex = install_autofill_skill_if_missing(home / ".codex" / "skills", dry_run=args.dry_run)
            if af_codex:
                written.append(af_codex)
            af_cmd = (
                "agent-autofill-server --service codex"
                if (args.use_installed_bin and has_autofill_server)
                else "uvx --from agent-autofill agent-autofill-server --service codex"
            )
            notes.append(f"Codex Autofill MCP: codex mcp add agent-autofill -- {af_cmd}")

    if do_cursor:
        written.append(install_skill(home / ".cursor" / "skills", dry_run=args.dry_run))
        if args.with_autofill:
            af_cursor = install_autofill_skill_if_missing(home / ".cursor" / "skills", dry_run=args.dry_run)
            if af_cursor:
                written.append(af_cursor)
            cursor_mcp = home / ".cursor" / "mcp.json"
            try:
                c_path, c_changed = _merge_mcp_servers_file(
                    cursor_mcp,
                    {
                        "faster-mac-use": _build_fmu_server_entry(args.use_installed_bin),
                        "agent-autofill": _build_autofill_server_entry(
                            "cursor",
                            args.use_installed_bin,
                            has_server_bin=has_autofill_server,
                        ),
                    },
                    dry_run=args.dry_run,
                    preserve_existing_servers={"faster-mac-use", "agent-autofill"},
                )
                if c_changed:
                    written.append(c_path)
            except (OSError, ValueError) as exc:
                notes.append(f"Cursor MCP config merge skipped ({cursor_mcp}): {exc}")

    if do_dsh:
        dsh_path = install_dsh_config(
            home,
            dry_run=args.dry_run,
            use_installed_bin=args.use_installed_bin,
            with_autofill=args.with_autofill,
            has_autofill_server=has_autofill_server,
        )
        written.append(dsh_path)
        notes.append(f"DeepSeek Harness (dsh) MCP ready ({dsh_path}): hot-reloads without restarting dsh.")

    if args.mcp_config is not None:
        mcp_dst = args.mcp_config.expanduser().resolve()
        servers_to_merge: dict[str, dict[str, Any]] = {
            "faster-mac-use": _build_fmu_server_entry(args.use_installed_bin),
        }
        if args.with_autofill:
            servers_to_merge["agent-autofill"] = _build_autofill_server_entry(
                "mcp-client",
                args.use_installed_bin,
                has_server_bin=has_autofill_server,
            )
        try:
            merged_path, merged_changed = _merge_mcp_servers_file(
                mcp_dst,
                servers_to_merge,
                dry_run=args.dry_run,
                preserve_existing_servers={"faster-mac-use", "agent-autofill"},
            )
            if merged_changed:
                written.append(merged_path)
            else:
                notes.append(f"Verified existing MCP entries in {merged_path} without clobbering.")
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: Could not update MCP config {mcp_dst}: {exc}\n")
            return 1

    if args.with_autofill:
        if args.use_installed_bin and not has_autofill_server:
            notes.append(
                "agent-autofill-server not found on PATH; auto-configured uvx fallback. "
                "Install permanently with: uv tool install agent-autofill  # or: pip install agent-autofill"
            )
        elif not has_autofill_cli and not has_autofill_server:
            if has_uvx:
                notes.append(
                    "Agent Autofill MCP auto-configured via uvx (launches on demand). "
                    "To seed Chrome addresses/logins or enable Mac Messages 2FA locally: "
                    "uvx --from agent-autofill agent-autofill start  (or: uv tool install agent-autofill)"
                )
            else:
                notes.append(
                    "agent-autofill and uvx were not found on PATH; install with: "
                    "pip install agent-autofill && agent-autofill start  "
                    "(or install uv from https://docs.astral.sh/uv/ so uvx launches agent-autofill automatically)."
                )
        else:
            notes.append(
                "Agent Hands + Vault bundle active: use `tab.prepareAutofill(purpose)` -> `match_form_fields` -> `tab.applyAutofill(...)`."
            )

    action = "Would write" if args.dry_run else "Installed"
    sys.stdout.write(f"# fmu-setup mode={'dry-run' if args.dry_run else 'applied'} files={len(written)}\n")
    for path in written:
        sys.stdout.write(f"- {action}: {path}\n")
    for note in notes:
        sys.stdout.write(f"Note: {note}\n")
    if not args.dry_run:
        from fmu.onboarding import maybe_print_star_hint

        maybe_print_star_hint(home=home, dry_run=False)
    return 0
