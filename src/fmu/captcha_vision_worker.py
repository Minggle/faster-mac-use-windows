# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Local reCAPTCHA image-grid worker, run under the isolated captcha-vision venv.

Reuses vision-ai-recaptcha-solver's YOLO detector and per-type handlers
unchanged; only their browser hooks (tile image URLs, tile clicks, target
keyword) are routed back to FMU, which owns the real Chrome tab and trusted
input. Protocol: one JSON object per line on stdin/stdout.

  parent -> {"op": "round", "title": str, "keyword": str}
  worker -> {"call": "image_urls"} | {"call": "click", "cells": [int]}   (parent replies {"result": ...})
  worker -> {"done": true, "action": "verify"|"reload", "clicked": [...], "type": str, "detail": str}
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from vision_ai_recaptcha_solver.captcha import square_handler
from vision_ai_recaptcha_solver.captcha.dynamic_handler import DynamicCaptchaHandler
from vision_ai_recaptcha_solver.captcha.selection_handler import SelectionCaptchaHandler
from vision_ai_recaptcha_solver.captcha.square_handler import SquareCaptchaHandler
from vision_ai_recaptcha_solver.config import SolverConfig
from vision_ai_recaptcha_solver.detector.yolo_detector import YOLODetector
from vision_ai_recaptcha_solver.exceptions import LowConfidenceError

_out = sys.stdout
sys.stdout = sys.stderr  # keep third-party prints off the protocol channel


def _send(msg: dict[str, Any]) -> None:
    _out.write(json.dumps(msg) + "\n")
    _out.flush()


def _call(msg: dict[str, Any]) -> Any:
    _send(msg)
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    return json.loads(line).get("result")


class _Tab:
    keyword = ""


class _Bridge:
    def get_image_urls(self, browser: Any) -> list[str]:
        return list(_call({"call": "image_urls"}) or [])

    def click_cells(self, browser: Any, cells: list[int]) -> None:
        _call({"call": "click", "cells": [int(c) for c in cells]})


class _Dynamic(_Bridge, DynamicCaptchaHandler):
    pass


class _Selection(_Bridge, SelectionCaptchaHandler):
    pass


class _Square(_Bridge, SquareCaptchaHandler):
    pass


square_handler.get_target_keyword = lambda browser, *a, **k: browser.keyword  # type: ignore[assignment]


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="fmu-captcha-vision-"))
    config = SolverConfig(download_dir=work, human_delay_mean=0.25, human_delay_sigma=0.1, default_timeout=21.0)
    detection_model = Path(sys.prefix) / "models" / "yolo12x.pt"
    detector = YOLODetector(
        model_path=config.model_path,
        detection_model_path=str(detection_model) if detection_model.exists() else config.detection_model_path,
        conf_threshold=config.conf_threshold,
        fourth_cell_threshold=config.fourth_cell_threshold,
        detection_conf_threshold=config.detection_conf_threshold,
    )
    detector.ensure_warmup_complete()
    handlers = {
        "square_4x4": _Square(detector, config),
        "dynamic_3x3": _Dynamic(detector, config),
        "selection_3x3": _Selection(detector, config),
    }
    _send({"ready": True})
    tab = _Tab()
    for line in sys.stdin:
        req = json.loads(line)
        if req.get("op") != "round":
            continue
        title = str(req.get("title") or "").lower()
        tab.keyword = str(req.get("keyword") or "").strip().lower()
        kind = "square_4x4" if "squares" in title else "dynamic_3x3" if "none" in title else "selection_3x3"
        target = detector.get_target_class(tab.keyword)
        if target is None:
            _send({"done": True, "action": "reload", "type": kind, "detail": f"unknown target '{tab.keyword}'"})
            continue
        try:
            clicked = handlers[kind].solve(tab, target)
        except LowConfidenceError as exc:
            _send({"done": True, "action": "reload", "type": kind, "detail": str(exc)[:160]})
            continue
        _send({"done": True, "action": "verify" if clicked else "reload", "clicked": clicked, "type": kind})


if __name__ == "__main__":
    main()
