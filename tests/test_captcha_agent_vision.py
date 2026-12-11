# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Agent-vision CAPTCHA fallback: grid handoff to the driving agent and its captchaTiles replies."""
from __future__ import annotations

import base64
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import browser_engine  # noqa: E402

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()


def _frame(imgs=None, **over):
    st = {
        "frame": True,
        "imageselect": True,
        "title": "Select all images with\nbuses\nClick verify once there are none left.",
        "imgs": imgs or [f"https://www.google.com/recaptcha/api2/payload?p={i}" for i in range(9)],
        "tiles": [{"x": 100 + i, "y": 200 + i} for i in range(9)],
        "verify": {"x": 500, "y": 600},
        "reload": {"x": 300, "y": 600},
        "errors": [],
        "frameRect": {"x": 10, "y": 20, "w": 400, "h": 580, "pageX": 10, "pageY": 120, "dpr": 2},
    }
    st.update(over)
    return st


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_engine.Path, "home", lambda: tmp_path)
    eng = browser_engine.BrowserEngine.__new__(browser_engine.BrowserEngine)
    eng.frames = [_frame()]
    eng.clicks = []
    eng.blocked = True
    eng.shots = []
    eng._recaptcha_frame = lambda sess: eng.frames[0] if len(eng.frames) == 1 else eng.frames.pop(0)
    eng._dispatch_captcha_click = lambda sess, x, y, warmth=True: eng.clicks.append((x, y, warmth))
    eng._captcha_blocked = lambda sess: (eng.blocked, {"kind": "recaptcha"})
    monkeypatch.setattr(browser_engine.time, "sleep", lambda s: None)
    sess = SimpleNamespace(
        is_extension=True,
        _raw_page=SimpleNamespace(chrome_tab_id=7),
        _raw_cdp=SimpleNamespace(send=lambda method, params: eng.shots.append(params) or {"data": PNG}),
    )
    return eng, sess


def test_handoff_saves_compact_grid_screenshot_and_tells_agent_how_to_answer(engine):
    eng, sess = engine
    av = eng._captcha_agent_vision_handoff(sess)
    assert av["grid"] == 3 and av["tiles"] == 9 and av["dynamic"] is True
    assert Path(av["path"]).read_bytes().startswith(b"\x89PNG")
    clip = eng.shots[0]["clip"]
    assert (clip["x"], clip["y"], clip["width"], clip["height"]) == (10, 120, 400, 580)
    assert clip["scale"] == pytest.approx(0.5)
    line = eng._captcha_agent_vision_line(av, "solveCaptcha:")
    assert 'reCAPTCHA asks "Select all images with buses Click verify once there are none left."' in line
    assert av["path"] in line and "captchaTiles" in line and "verify:false" in line


def test_tiles_are_clicked_then_verified_and_solved_resumes(engine):
    eng, sess = engine

    def click(sess_, x, y, warmth=True):
        eng.clicks.append((x, y, warmth))
        if (x, y) == (500, 600):
            eng.blocked = False

    eng._dispatch_captcha_click = click
    line, solved = eng._captcha_agent_tiles(sess, {"tiles": [1, 9], "verify": True})
    assert solved and "solved" in line
    assert eng.clicks == [(100.0, 200.0, False), (108.0, 208.0, False), (500.0, 600.0, False)]


def test_dynamic_round_waits_for_replacements_and_returns_next_screenshot(engine):
    eng, sess = engine
    replaced = _frame(imgs=["new-0"] + [f"https://www.google.com/recaptcha/api2/payload?p={i}" for i in range(1, 9)])
    eng.frames = [_frame(), replaced]
    line, solved = eng._captcha_agent_tiles(sess, {"tiles": [1], "verify": False})
    assert not solved
    assert line.startswith("captchaTiles: clicked 1 tile(s) (no verify); needs your vision")
    assert eng.clicks == [(100.0, 200.0, False)]


def test_bad_tile_numbers_and_missing_grid_are_reported(engine):
    eng, sess = engine
    assert eng._captcha_agent_tiles(sess, {"tiles": [10]})[0] == "ERROR captchaTiles: tiles [10] out of range 1-9"
    eng.frames = [_frame(imageselect=False)]
    assert "no reCAPTCHA image grid is open" in eng._captcha_agent_tiles(sess, {"tiles": [1]})[0]
    eng.blocked = False
    assert eng._captcha_agent_tiles(sess, {"tiles": [1]}) == ("captchaTiles: challenge already cleared", True)
