# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows OcrBackend (M2 honest minimal stub; Windows.Media.Ocr arrives in M3)."""

from __future__ import annotations

from typing import Any


class WindowsOcrBackend:
    """Milestone 2 Windows OcrBackend stub raising NotImplementedError until Milestone 3."""

    def recognize_image(
        self,
        image_path: str,
        *,
        clip: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        _ = (image_path, clip)
        raise NotImplementedError(
            "Windows OCR backend (Windows.Media.Ocr) is not implemented yet (scheduled for Milestone 3)."
        )
