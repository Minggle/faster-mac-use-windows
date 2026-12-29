# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""A Submit click on a page with an unsolved CAPTCHA solves it first, then clicks with a fresh token."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu.cua_runtime import FasterMacUseRuntime  # noqa: E402

PAGE = """<!doctype html><html><body><main>
<form onsubmit="event.preventDefault(); document.getElementById('out').textContent = 'SUBMITTED_WITH_' + (document.querySelector('[name=g-recaptcha-response]').value ? 'TOKEN' : 'NO_TOKEN');">
<input name="email" value="a@b.c">
<iframe src="https://www.google.com/recaptcha/api2/anchor?k=K&size=explicit" style="width:304px;height:78px;border:0"></iframe>
<textarea name="g-recaptcha-response" style="display:none"></textarea>
<button type="submit">Submit</button>
</form>
<div id="out">waiting</div>
<script>%s</script>
</main></body></html>"""


class TestCaptchaPreSubmit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rt = FasterMacUseRuntime()
        cls.rt._is_mcp_stdio = False
        cls.tmp = tempfile.TemporaryDirectory()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.rt.shutdown()
        cls.tmp.cleanup()

    def _run(self, name: str, script: str, timeout_ms: int) -> str:
        page = Path(self.tmp.name) / f"{name}.html"
        page.write_text(PAGE % script, encoding="utf-8")
        return self.rt.execute(
            {
                "mode": "headless",
                "url": page.resolve().as_uri(),
                "defaultCaptchaHandoff": True,
                "steps": [
                    {"op": "click", "target": "Submit", "captchaTimeoutMs": timeout_ms},
                    {"op": "evaluate", "code": "return document.getElementById('out').textContent;"},
                ],
            }
        )

    def test_submit_waits_for_solve_then_clicks_with_token(self) -> None:
        out = self._run("solves", "setTimeout(() => { document.querySelector('[name=g-recaptcha-response]').value = 'TOKEN_1234567890ABCDEF'; }, 1200);", 15000)
        self.assertIn("solveCaptcha (before submit): solved via", out)
        self.assertIn("SUBMITTED_WITH_TOKEN", out)

    def test_submit_is_withheld_while_captcha_stays_unsolved(self) -> None:
        out = self._run("stuck", "", 5000)
        self.assertIn("did not click Submit past the unsolved CAPTCHA", out)
        self.assertNotIn("SUBMITTED_WITH", out)

    def test_opt_out_clicks_immediately(self) -> None:
        page = Path(self.tmp.name) / "optout.html"
        page.write_text(PAGE % "", encoding="utf-8")
        out = self.rt.execute(
            {
                "mode": "headless",
                "url": page.resolve().as_uri(),
                "defaultCaptchaHandoff": True,
                "steps": [
                    {"op": "click", "target": "Submit", "captchaSolve": False},
                    {"op": "evaluate", "code": "return document.getElementById('out').textContent;"},
                ],
            }
        )
        self.assertIn("SUBMITTED_WITH_NO_TOKEN", out)


if __name__ == "__main__":
    unittest.main()
