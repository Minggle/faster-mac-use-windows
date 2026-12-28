# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
from __future__ import annotations

import io
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import captcha_solver, setup_cmd  # noqa: E402


@pytest.fixture
def provider():
    def use(name: str):
        captcha_solver._cached_config = {"provider": name, "api_key": "k"}

    yield use
    captcha_solver._cached_config = None


def _capture(responses):
    sent = []

    def fake_post(url, payload, timeout_s=30.0):
        sent.append((url.rsplit("/", 1)[-1], payload))
        return responses.pop(0)

    return sent, fake_post


@pytest.mark.parametrize(
    ("name", "kind", "task_type", "fields"),
    [
        ("capsolver", "recaptcha", "ReCaptchaV2TaskProxyLess", {"recaptchaDataSValue": "S1", "pageAction": "SA"}),
        ("capsolver", "cloudflare_turnstile", "AntiTurnstileTaskProxyLess", {"metadata": {"action": "login", "cdata": "CD"}}),
        ("2captcha", "cloudflare_turnstile", "TurnstileTaskProxyless", {"action": "login", "data": "CD"}),
        ("capmonster", "cloudflare_turnstile", "TurnstileTask", {"pageAction": "login", "data": "CD"}),
    ],
)
def test_provider_task_names_and_page_params(provider, name, kind, task_type, fields):
    provider(name)
    sent, fake = _capture([{"errorId": 0, "taskId": "t1"}])
    with patch.object(captcha_solver, "_post_json", fake):
        captcha_solver.submit_task(kind, "KEY", "https://x.test/p", extra={"dataS": "S1", "sa": "SA", "action": "login", "cdata": "CD"})
    task = sent[0][1]["task"]
    assert task["type"] == task_type
    for key, val in fields.items():
        assert task[key] == val


def test_hcaptcha_and_challenge_pages_are_not_sent_to_token_providers(provider):
    for name in ("capsolver", "2captcha", "anticaptcha", "capmonster"):
        provider(name)
        assert not captcha_solver.solver_supports("hcaptcha")
        assert not captcha_solver.solver_supports("cloudflare_challenge")
        with pytest.raises(captcha_solver.CaptchaSolverError, match="does not support hcaptcha"):
            captcha_solver.submit_task("hcaptcha", "KEY", "https://x.test")


def test_failed_task_stops_polling_and_balance_reads_provider(provider):
    provider("capsolver")
    sent, fake = _capture([{"errorId": 0, "status": "failed", "errorDescription": "ERROR_CAPTCHA_UNSOLVABLE"}, {"errorId": 0, "balance": 4.25}])
    with patch.object(captcha_solver, "_post_json", fake), patch.object(captcha_solver.time, "sleep", lambda s: None):
        with pytest.raises(captcha_solver.CaptchaSolverError, match="UNSOLVABLE"):
            captcha_solver.poll_task("t1", timeout_s=30)
        assert captcha_solver.get_balance() == 4.25
    assert [c[0] for c in sent] == ["getTaskResult", "getBalance"]


def test_configure_solver_validates_then_saves_private_config(provider, tmp_path, monkeypatch):
    cfg = tmp_path / "captcha_solver.json"
    monkeypatch.setattr(captcha_solver, "_CONFIG_PATH", cfg)
    balances = iter([captcha_solver.CaptchaSolverError("ERROR_KEY_DOES_NOT_EXIST"), 1.5])

    def fake_balance():
        val = next(balances)
        if isinstance(val, Exception):
            raise val
        return val

    with patch.object(captcha_solver, "get_balance", fake_balance):
        with pytest.raises(captcha_solver.CaptchaSolverError):
            captcha_solver.configure_solver("capsolver", "bad")
        assert not cfg.exists()
        assert captcha_solver.configure_solver("capsolver", " good\n") == 1.5
    assert cfg.stat().st_mode & 0o777 == 0o600
    assert '"api_key": "good"' in cfg.read_text()

    captcha_solver._cached_config = None
    monkeypatch.setenv("CAPSOLVER_API_KEY", "env-key-1")
    env_cfg = captcha_solver.get_solver_config(refresh=True)
    assert env_cfg is not None and env_cfg["provider"] == "capsolver"
    monkeypatch.delenv("CAPSOLVER_API_KEY", raising=False)
    captcha_solver._cached_config = None


def test_solver_setup_dry_run_skips_key_read_validation_and_write(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / ".fmu" / "captcha_solver.json"
    monkeypatch.setattr(captcha_solver, "_CONFIG_PATH", cfg)
    stdin = io.StringIO("dummy-key\n")
    monkeypatch.setattr(sys, "stdin", stdin)

    with patch.object(captcha_solver, "get_balance", return_value=1.5) as get_balance:
        assert setup_cmd.run_setup(["--captcha-solver", "capsolver", "--dry-run"]) == 0

    get_balance.assert_not_called()
    assert stdin.tell() == 0
    assert not cfg.exists()
    preview = capsys.readouterr().out
    assert "would" in preview.lower()
    assert "capsolver" in preview
    assert "~/.fmu/captcha_solver.json" in preview
