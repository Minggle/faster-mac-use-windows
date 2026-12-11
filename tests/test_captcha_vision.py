# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import captcha_vision  # noqa: E402


def _frame(**over):
    tiles = [{"x": 100 + 10 * i, "y": 200 + 10 * i} for i in range(9)]
    st = {
        "frame": True,
        "imageselect": True,
        "title": "Select all images with\nbuses\nClick verify once there are none left.",
        "keyword": "buses",
        "imgs": ["https://www.google.com/recaptcha/api2/payload?p=x"] * 9,
        "tiles": tiles,
        "verify": {"x": 500, "y": 600},
        "reload": {"x": 300, "y": 600},
        "blocked": "",
    }
    st.update(over)
    return st


def test_round_clicks_worker_cells_then_verify_until_solved(tmp_path):
    clicks: list[tuple[float, float]] = []
    state = {"solved": False}

    def fake_round(title, keyword, on_call):
        assert keyword == "buses"
        assert len(on_call({"call": "image_urls"})) == 9
        on_call({"call": "click", "cells": [1, 3]})
        return {"done": True, "action": "verify", "clicked": [1, 3], "type": "dynamic_3x3"}

    def click(x, y):
        clicks.append((x, y))
        if (x, y) == (500, 600):
            state["solved"] = True

    with patch.object(captcha_vision, "_round", fake_round), patch.object(captcha_vision, "_trace", lambda row: None):
        res = captcha_vision.solve_recaptcha_grid(lambda: _frame(), click, lambda: state["solved"], time.monotonic() + 30)
    assert res["solved"] is True
    assert clicks == [(100.0, 200.0), (120.0, 220.0), (500.0, 600.0)]
    assert res["rounds"] == ["dynamic_3x3:verify:2"]


def test_unknown_target_reloads_and_blocked_challenge_stops():
    clicks: list[tuple[float, float]] = []
    frames = iter([_frame(), _frame(), _frame(blocked="Try again later. Your computer may be sending automated queries.")])

    with patch.object(
        captcha_vision, "_round", lambda *a: {"done": True, "action": "reload", "type": "selection_3x3"}
    ), patch.object(captcha_vision, "_trace", lambda row: None), patch.object(captcha_vision.time, "sleep", lambda s: None):
        res = captcha_vision.solve_recaptcha_grid(lambda: next(frames), lambda x, y: clicks.append((x, y)), lambda: False, time.monotonic() + 30)
    assert clicks[0] == (300.0, 600.0)
    assert res["solved"] is False
    assert "refused challenges" in res["detail"]


def test_vision_unavailable_without_venv(tmp_path, monkeypatch):
    monkeypatch.delenv("FMU_CAPTCHA_VISION_PYTHON", raising=False)
    monkeypatch.setattr(captcha_vision, "VENV_DIR", tmp_path / "missing")
    assert captcha_vision.vision_available() is False
    monkeypatch.setenv("FMU_CAPTCHA_VISION_PYTHON", sys.executable)
    assert captcha_vision.vision_python() == sys.executable
