# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Faster Mac Use (fmu): Background-first Browser ('Agent' Tab Group) & macOS Accessibility engine."""

import hashlib
from pathlib import Path

__version__ = "1.0.1"
ATTRIBUTION = "Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)"


def _runtime_version() -> str:
    # Hash shipped sources once, when the process loads them. A long-lived
    # daemon must not report a newer checkout's version after a git pull.
    package = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for path in sorted(package.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return f"{__version__}+g{digest.hexdigest()[:12]}"


RUNTIME_VERSION = _runtime_version()
