# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import os

import _test_env  # noqa: F401

# Offline browser tests must not start an asynchronous AX build while
# native tests are exercising the boot lock. The direct GUI suite uses it.
os.environ["FMU_MENUBAR"] = "0"


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live_macos: compile or drive real macOS GUI fixtures (opt in with FMU_RUN_LIVE_MACOS_FIXTURES=1)",
    )


def pytest_collection_modifyitems(config, items):
    if os.environ.get("FMU_RUN_LIVE_MACOS_FIXTURES") == "1":
        return
    removed = [item for item in items if "live_macos" in item.keywords]
    if removed:
        items[:] = [item for item in items if "live_macos" not in item.keywords]
        config.hook.pytest_deselected(items=removed)
