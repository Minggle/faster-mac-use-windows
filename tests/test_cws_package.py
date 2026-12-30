# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Exercise the release command against an isolated copy of the extension."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def extension(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts/package_cws.py", scripts)
    return shutil.copytree(ROOT / "extension", tmp_path / "extension")


def package(extension, *, check=True):
    return subprocess.run(
        [sys.executable, "scripts/package_cws.py"], cwd=extension.parent,
        capture_output=True, text=True, check=check,
    )


def test_store_archive_is_complete_and_reproducible(extension):
    result = package(extension)
    path, = (extension.parent / "dist").glob("*.zip")
    first = path.read_bytes()
    assert str(path) in result.stdout
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["manifest_version"] == 3
        assert 0 < len(manifest["description"]) <= 132
        assert manifest["host_permissions"] == ["<all_urls>"]
        assert set(manifest["permissions"]) == {
            "tabs", "tabGroups", "scripting", "debugger", "alarms", "storage",
            "management", "downloads", "downloads.ui", "declarativeNetRequestWithHostAccess",
        }
        assert set(manifest["icons"]) == {"16", "48", "128"}
        modules = [p.relative_to(extension).as_posix() for p in (extension / "lib").glob("*.js")]
        expected = ["manifest.json", "background.js", *modules, *manifest["icons"].values()]
        assert archive.namelist() == sorted(expected)
        for name in expected:
            if name != "manifest.json":
                assert archive.read(name) == (extension / name).read_bytes()

    os.utime(extension / "background.js", (1234567890, 1234567890))
    for junk in (".DS_Store", "test.js", "lib/debug.test.js", "icons/preview.png", "key.pem"):
        (extension / junk).write_text("not for release")
    package(extension)
    assert path.read_bytes() == first


@pytest.mark.parametrize("field,value", [
    ("manifest_version", 2), ("name", " "), ("name", "x" * 46),
    ("description", "x" * 133), ("short_name", "x" * 13),
    ("background", {"scripts": ["background.js"]}),
    ("version", "0.0"), ("version", "1.02"), ("version", "1.2.3.4.5"),
    ("version", "65536"), ("version", "1.beta"), ("version", 1),
])
def test_invalid_manifest_fails_before_packaging(extension, field, value):
    path = extension / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest[field] = value
    path.write_text(json.dumps(manifest))
    result = package(extension, check=False)
    assert result.returncode != 0 and field in result.stderr
    assert not (extension.parent / "dist").exists()


def test_wrong_size_icon_fails_before_packaging(extension):
    shutil.copy(extension / "icons/16.png", extension / "icons/128.png")
    result = package(extension, check=False)
    assert result.returncode != 0 and "128x128 PNG" in result.stderr
    assert not (extension.parent / "dist").exists()
