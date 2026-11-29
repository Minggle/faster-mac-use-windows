# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows OcrBackend powered by Windows.Media.Ocr (WinRT) and Pillow."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


def _run_coro(coro_fn: Any) -> Any:
    try:
        asyncio.get_running_loop()
        in_running_loop = True
    except RuntimeError:
        in_running_loop = False
    if in_running_loop:
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(coro_fn())).result()
    return asyncio.run(coro_fn())


class WindowsOcrBackend:
    """Runs Windows.Media.Ocr on an image file without focus or UI disruption."""

    def recognize_image(
        self,
        image_path: str,
        *,
        clip: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        path = Path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"OCR image not found: {image_path}")

        from PIL import Image

        try:
            with Image.open(path) as im:
                rgba = im.convert("RGBA")
                w, h = rgba.size
                if w <= 0 or h <= 0:
                    raise ValueError(f"OCR image has invalid dimensions {w}x{h}: {image_path}")
                bgra_bytes = rgba.tobytes("raw", "BGRA")
        except (FileNotFoundError, ValueError):
            raise
        except Exception as exc:
            raise ValueError(f"Unable to decode OCR image {image_path!r}: {exc}") from exc

        from winrt.windows.graphics.imaging import (
            BitmapAlphaMode,
            BitmapPixelFormat,
            SoftwareBitmap,
        )
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import Buffer

        langs = list(OcrEngine.available_recognizer_languages)
        if not langs:
            raise RuntimeError(
                "Windows.Media.Ocr unavailable: no OCR recognizer language packs installed"
            )

        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            engine = OcrEngine.try_create_from_language(langs[0])
        if engine is None:
            raise RuntimeError("Windows.Media.Ocr failed to initialize OcrEngine")

        ibuf = Buffer(len(bgra_bytes))
        ibuf.length = len(bgra_bytes)
        memoryview(ibuf)[:] = bgra_bytes

        bitmap = SoftwareBitmap.create_copy_from_buffer(
            ibuf,
            BitmapPixelFormat.BGRA8,
            w,
            h,
            BitmapAlphaMode.PREMULTIPLIED,
        )

        async def _recognize() -> Any:
            return await engine.recognize_async(bitmap)

        ocr_res = _run_coro(_recognize)

        clip_map = clip or {}
        clip_x = float(clip_map.get("x", 0.0) or 0.0)
        clip_y = float(clip_map.get("y", 0.0) or 0.0)
        clip_w = float(clip_map.get("w", 0.0) or 0.0)
        clip_h = float(clip_map.get("h", 0.0) or 0.0)
        scale_x = (clip_w / float(w)) if clip_w > 0 else 1.0
        scale_y = (clip_h / float(h)) if clip_h > 0 else 1.0

        items: list[dict[str, Any]] = []
        lines = list(getattr(ocr_res, "lines", None) or ())
        for line in lines:
            line_text = " ".join(str(getattr(line, "text", "") or "").split())
            if not line_text:
                continue
            words = list(getattr(line, "words", None) or ())
            if words:
                rects = [wd.bounding_rect for wd in words]
                min_x = min(float(r.x) for r in rects)
                min_y = min(float(r.y) for r in rects)
                max_x = max(float(r.x) + float(r.width) for r in rects)
                max_y = max(float(r.y) + float(r.height) for r in rects)
                mid_x = (min_x + max_x) / 2.0
                mid_y = (min_y + max_y) / 2.0
                box_w = max(0.0, max_x - min_x)
                box_h = max(0.0, max_y - min_y)
                cx = int(round(clip_x + mid_x * scale_x))
                cy = int(round(clip_y + mid_y * scale_y))
                bw = max(1, int(round(box_w * scale_x)))
                bh = max(1, int(round(box_h * scale_y)))
            else:
                cx = int(round(clip_x))
                cy = int(round(clip_y))
                bw = 1
                bh = 1
            items.append(
                {
                    "uid": f"@ocr{len(items) + 1}",
                    "label": line_text,
                    "x": cx,
                    "y": cy,
                    "w": bw,
                    "h": bh,
                }
            )
        return items
