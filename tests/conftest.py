# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
from __future__ import annotations

import os
import tempfile

os.environ.setdefault("FMU_TAB_LEDGER", os.path.join(tempfile.mkdtemp(prefix="fmu-test-ledger-"), "agent-tabs.json"))
