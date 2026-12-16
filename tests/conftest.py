# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import os

import _test_env  # noqa: F401

# Offline browser tests must not start an asynchronous AX build while
# native tests are exercising the boot lock. The direct GUI suite uses it.
os.environ["FMU_MENUBAR"] = "0"
