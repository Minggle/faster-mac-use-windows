#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Sync release manifests to the project version, preserving their formatting."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]


def read_project(path: Path) -> dict[str, object]:
    raw = path.read_text(encoding="utf-8")
    if tomllib is not None:
        return dict(tomllib.loads(raw).get("project", {}))
    out: dict[str, object] = {}
    for key in ("version", "license"):
        m = re.search(rf'(?m)^{key}\s*=\s*"([^"]+)"', raw)
        if m:
            out[key] = m.group(1)
    return out


JSON_FILES = {
    ".claude-plugin/marketplace.json": 2,
    ".claude-plugin/plugin.json": 1,
    "extension/manifest.json": 1,
    "npm/faster-mac-use/package.json": 1,
    "server.json": 2,
    "src/fmu/bundle/antigravity/plugin.json": 1,
}

# Prefixes identify the version fields without replacing unrelated strings.
FIELDS = {
    "pyproject.toml": (r'^version\s*=\s*', 1),
    "src/fmu/__init__.py": (r'^__version__\s*=\s*', 1),
    "src/fmu/browser_runtime_js.py": (r'^(?:_FMU_RUNTIME_VERSION|  const FMU_RUNTIME_VERSION)\s*=\s*', 2),
    "extension/background.js": (r'^\s*const extVer = .*?\|\|\s*', 1),
    **{name: (r'^\s*"version"\s*:\s*', count) for name, count in JSON_FILES.items()},
}


def version_changes(root: Path, version: str) -> dict[Path, str]:
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError(f"Expected a three-part release version, got {version!r}")
    changes = {}
    for name, (prefix, expected) in FIELDS.items():
        path = root / name
        original = path.read_text(encoding="utf-8")
        if name in JSON_FILES:
            json.loads(original)
        updated, count = re.subn(rf'({prefix})"[^"]*"', rf'\g<1>"{version}"', original, flags=re.MULTILINE)
        if count != expected:
            raise ValueError(f"{name} has {count} version fields, expected {expected}")
        if updated != original:
            changes[path] = updated
    return changes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", nargs="?", help="new X.Y.Z (defaults to pyproject.toml)")
    parser.add_argument("--check", action="store_true", help="report drift without writing files")
    args = parser.parse_args()
    version = args.version or str(read_project(ROOT / "pyproject.toml")["version"])
    try:
        changes = version_changes(ROOT, version)
    except ValueError as exc:
        parser.error(str(exc))
    for path, updated in changes.items():
        print(path.relative_to(ROOT))
        if not args.check:
            path.write_text(updated, encoding="utf-8")
    if args.check and changes:
        return 1
    print(f"{len(FIELDS)} manifests aligned at {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
