#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Build the Chrome Web Store upload with python3 scripts/package_cws.py."""

import hashlib
import json
from pathlib import Path
import struct
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "autofill", "cdp_input", "debugger", "downloads", "eval_upload", "execute_batch",
    "network", "rpc_tabs", "screencast", "state", "tab_claims",
)
ICON_SIZES = (16, 48, 128)


def validate_manifest(manifest: dict) -> None:
    if manifest.get("manifest_version") != 3:
        raise ValueError("Expected manifest_version 3")
    background = manifest.get("background", {})
    if background.get("service_worker") != "background.js" or background.get("type") != "module":
        raise ValueError("Expected background.js as an MV3 module service worker")
    for field, limit in (("name", 45), ("short_name", 12), ("description", 132)):
        value = manifest.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"{field} must contain 1 to {limit} characters")
    version = manifest.get("version")
    parts = version.split(".") if isinstance(version, str) else []
    if not 1 <= len(parts) <= 4 or all(part == "0" for part in parts):
        raise ValueError(f"Invalid Chrome extension version {version!r}")
    for part in parts:
        if not (part.isascii() and part.isdecimal() and len(part) <= 5):
            raise ValueError(f"Invalid Chrome extension version {version!r}")
        if part != str(int(part)) or int(part) > 65535:
            raise ValueError(f"Invalid Chrome extension version {version!r}")


def build_zip(source: Path, dist: Path) -> Path:
    manifest = json.loads((source / "manifest.json").read_bytes())
    validate_manifest(manifest)
    manifest["icons"] = {str(size): f"icons/{size}.png" for size in ICON_SIZES}
    files = {
        "manifest.json": (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode(),
        "background.js": (source / "background.js").read_bytes(),
    }
    for module in MODULES:
        name = f"lib/{module}.js"
        files[name] = (source / name).read_bytes()
    for size in ICON_SIZES:
        name = manifest["icons"][str(size)]
        data = (source / name).read_bytes()
        if data[:24] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", size, size):
            raise ValueError(f"Expected a {size}x{size} PNG at {name}")
        files[name] = data

    dist.mkdir(parents=True, exist_ok=True)
    path = dist / f"faster-mac-use-{manifest['version']}.zip"
    with ZipFile(path, "w") as archive:
        for name, data in sorted(files.items()):
            # ZipInfo defaults to 1980-01-01 and stored bytes, independent of mtimes and zlib.
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)
    return path


if __name__ == "__main__":
    release = build_zip(ROOT / "extension", ROOT / "dist")
    print(f"{release} ({release.stat().st_size} bytes)")
    print(f"SHA256 {hashlib.sha256(release.read_bytes()).hexdigest()}")
    with ZipFile(release) as archive:
        print(*archive.namelist(), sep="\n")
