# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS OcrBackend delegating image OCR to Apple Vision via MacNativeEngine (fmu-ax)."""

from __future__ import annotations

import re
from typing import Any

_OCR_LINE_RE = re.compile(
    r'^(@ocr\d+)\s+canvas-text\s+"([^"]+)"\s+\((-?\d+),(-?\d+)\)(?:\s+\[(\d+)x(\d+)\])?'
)


class MacOcrBackend:
    """Runs Apple Vision OCR on an image file using fmu-ax."""

    def recognize_image(
        self,
        image_path: str,
        *,
        clip: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        from fmu.platform.macos.desktop import MacNativeEngine

        clip_map = clip or {}
        raw_ocr = MacNativeEngine().execute(
            {
                "imagePath": str(image_path),
                "clipX": float(clip_map.get("x", 0)),
                "clipY": float(clip_map.get("y", 0)),
                "clipW": float(clip_map.get("w", 0)),
                "clipH": float(clip_map.get("h", 0)),
            }
        )
        items: list[dict[str, Any]] = []
        for line in raw_ocr.splitlines():
            m = _OCR_LINE_RE.match(line.strip())
            if m:
                uid, lbl, x_s, y_s, w_s, h_s = m.groups()
                items.append(
                    {
                        "uid": uid,
                        "label": lbl,
                        "x": int(x_s),
                        "y": int(y_s),
                        "w": int(w_s or 0),
                        "h": int(h_s or 0),
                    }
                )
        return items
