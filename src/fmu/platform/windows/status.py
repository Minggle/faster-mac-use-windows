# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows StatusNotifier implementation."""

from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Any


class WindowsStatusNotifier:
    """Lightweight Windows status adapter without a macOS menu bar HUD."""

    def available(self) -> bool:
        return False

    def default_stop_file(self) -> Path:
        return Path(tempfile.gettempdir()) / "fmu-stop.json"

    def preview_image_path(self) -> Path | None:
        return None

    def notify_status(self, state: str, detail: dict[str, Any] | None = None) -> None:
        _ = (state, detail)

    def status_action(
        self,
        action: dict[str, Any],
        *,
        socket_path: str | None = None,
    ) -> str | None:
        _ = (action, socket_path)
        return None
