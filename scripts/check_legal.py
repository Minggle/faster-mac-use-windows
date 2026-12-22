#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Verify legal files, SPDX headers, MIT skill boundary, and manifest version alignment."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

from bump_version import read_project, version_changes

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_LEGAL_FILES = (
    "LICENSE",
    "CLA.md",
    "ATTRIBUTION.md",
    "TRADEMARKS.md",
    "NOTICE",
    "server.json",
    "glama.json",
    "Dockerfile",
    "src/fmu/bundle/skills/browser-routing/LICENSE",
    ".agents/skills/browser-routing/LICENSE",
    "skills/browser-routing/LICENSE",
    "skills/mac-background-use/LICENSE",
    "skills/website-to-cli/LICENSE",
    "skills/zero-token-web-qa/LICENSE",
    "npm/faster-mac-use/LICENSE",
    "npm/faster-mac-use/package.json",
    "sites/LICENSE",
)

SKILL_PATHS = (
    "src/fmu/bundle/skills/browser-routing",
    ".agents/skills/browser-routing",
    "skills/browser-routing",
    "skills/mac-background-use",
    "skills/website-to-cli",
    "skills/zero-token-web-qa",
)

MIT_EXTRA_LICENSES = (
    "npm/faster-mac-use/LICENSE",
    "sites/LICENSE",
)

SOURCE_EXTENSIONS = {".py", ".swift", ".js", ".ts", ".sh"}


def _tracked_source_files(subdir: str) -> list[Path]:
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", subdir],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        candidates = [ROOT / line for line in proc.stdout.splitlines() if line.strip()]
    else:
        candidates = sorted((ROOT / subdir).rglob("*"))
    return sorted(
        p for p in candidates if p.is_file() and p.suffix in SOURCE_EXTENSIONS
    )


def _has_mit_frontmatter(skill_md: Path) -> bool:
    text = skill_md.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
    if not m:
        return False
    return bool(re.search(r"(?m)^license:\s*MIT\s*$", m.group(1)))


def main() -> int:
    errors: list[str] = []

    for rel in REQUIRED_LEGAL_FILES:
        path = ROOT / rel
        if not path.is_file() or path.stat().st_size == 0:
            errors.append(f"Missing or empty required file: {rel}")

    skill_licenses: list[bytes] = []
    for rel_dir in SKILL_PATHS:
        lic = ROOT / rel_dir / "LICENSE"
        if lic.is_file():
            content = lic.read_bytes()
            skill_licenses.append(content)
            if b"MIT License" not in content:
                errors.append(f"Skill LICENSE is not MIT: {rel_dir}/LICENSE")
        skill_md = ROOT / rel_dir / "SKILL.md"
        if not skill_md.is_file() or not _has_mit_frontmatter(skill_md):
            errors.append(f"Missing `license: MIT` frontmatter: {rel_dir}/SKILL.md")
    if len(skill_licenses) >= 2 and any(lic != skill_licenses[0] for lic in skill_licenses[1:]):
        errors.append("Skill LICENSE files differ across skill directories")

    for rel_lic in MIT_EXTRA_LICENSES:
        lic_path = ROOT / rel_lic
        if lic_path.is_file() and b"MIT License" not in lic_path.read_bytes():
            errors.append(f"Expected MIT License in {rel_lic}")

    npm_pkg_path = ROOT / "npm" / "faster-mac-use" / "package.json"
    if npm_pkg_path.is_file():
        npm_pkg = json.loads(npm_pkg_path.read_text(encoding="utf-8"))
        if npm_pkg.get("license") != "MIT":
            errors.append(f"npm/faster-mac-use/package.json license must be MIT (got {npm_pkg.get('license')!r})")

    checked_files = 0
    for subdir in ("src", "extension"):
        for src_file in _tracked_source_files(subdir):
            checked_files += 1
            rel = src_file.relative_to(ROOT)
            head = src_file.read_text(encoding="utf-8")[:400]
            if "SPDX-License-Identifier: AGPL-3.0-only" not in head:
                errors.append(f"Missing AGPL-3.0-only SPDX header: {rel}")
            if "ATTRIBUTION.md" not in head:
                errors.append(f"Missing Section 7 ATTRIBUTION.md notice: {rel}")

    project = read_project(ROOT / "pyproject.toml")
    pyproject_version = project.get("version")
    pyproject_license = project.get("license")
    if pyproject_license != "AGPL-3.0-only":
        errors.append(f"pyproject.toml license must be AGPL-3.0-only (got {pyproject_license!r})")

    glama = json.loads((ROOT / "glama.json").read_text(encoding="utf-8"))
    if glama.get("license") != "AGPL-3.0-only":
        errors.append(f"glama.json license must be AGPL-3.0-only (got {glama.get('license')!r})")

    for path in version_changes(ROOT, str(pyproject_version)):
        errors.append(f"Version mismatch in {path.relative_to(ROOT)} (expected {pyproject_version})")

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(
        f"Legal audit passed: {len(REQUIRED_LEGAL_FILES)} legal/registry files present, "
        f"{checked_files} tracked source files verified (AGPL-3.0-only + Section 7), "
        f"MIT skill boundary verified, versions aligned at {pyproject_version}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
