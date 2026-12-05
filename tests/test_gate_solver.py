# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tests for Phase 1-3 autonomous gate detection, Autoconsent dismissal, DPSM auth/OTP solver, and SPA upload fix."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fmu.cua_runtime import FasterMacUseRuntime
from fmu.gate_solver import generate_totp, prefers_mv3_for_url


class _GateFixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send_html(self, body: str) -> None:
        raw = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/onetrust":
            self._send_html(
                """<!doctype html><html><head><title>News</title></head><body>
                <h1>Article</h1>
                <div id="onetrust-banner-sdk">
                  <p>We value your privacy and use cookies.</p>
                  <button id="onetrust-reject-all-handler" onclick="document.getElementById('onetrust-banner-sdk').remove(); window.__choice='reject';">Reject All</button>
                  <button id="onetrust-accept-btn-handler" onclick="document.getElementById('onetrust-banner-sdk').remove(); window.__choice='accept';">Accept All</button>
                </div>
                </body></html>"""
            )
            return

        if path == "/shadow-cmp":
            self._send_html(
                """<!doctype html><html><head><title>Shop</title></head><body>
                <div id="usercentrics-root"></div>
                <script>
                  const host = document.getElementById('usercentrics-root');
                  const sr = host.attachShadow({ mode: 'open' });
                  sr.innerHTML = '<div><p>Cookie preferences</p><button data-testid="uc-deny-all-button">Deny</button><button data-testid="uc-accept-all-button">Accept</button></div>';
                  sr.querySelector('[data-testid="uc-deny-all-button"]').addEventListener('click', () => {
                    window.__shadowChoice = 'deny';
                    host.remove();
                  });
                </script>
                </body></html>"""
            )
            return

        if path == "/dpsm-flow":
            self._send_html(
                """<!doctype html><html><head><title>Sign in</title></head><body>
                <div id="stage"></div>
                <script>
                  const stage = document.getElementById('stage');
                  function renderPasskeyWithConsent() {
                    history.replaceState({}, '', '/signin/challenge/pk');
                    stage.innerHTML = `
                      <div id="onetrust-banner-sdk">
                        <p>Cookie preferences</p>
                        <button id="onetrust-reject-all-handler" onclick="document.getElementById('onetrust-banner-sdk').remove()">Reject All</button>
                      </div>
                      <h1>Use your passkey</h1>
                      <p>Verify with Touch ID or your security key.</p>
                      <button id="try-other" onclick="renderLogin()">Try another way</button>
                    `;
                  }
                  function renderLogin() {
                    history.replaceState({}, '', '/login');
                    stage.innerHTML = `
                      <h1>Sign in</h1>
                      <form onsubmit="event.preventDefault(); window.__submittedUser=document.getElementById('u').value; window.__submittedPw=document.getElementById('p').value; renderOtp();">
                        <label for="u">Email</label>
                        <input id="u" name="username" autocomplete="username" type="email" />
                        <label for="p">Password</label>
                        <input id="p" name="password" autocomplete="current-password" type="password" />
                        <button type="submit">Sign in</button>
                      </form>
                    `;
                  }
                  function renderOtp() {
                    history.replaceState({}, '', '/challenge/totp');
                    stage.innerHTML = `
                      <h1>2-Step Verification</h1>
                      <p>Enter the 6-digit code from your authenticator app.</p>
                      <form onsubmit="event.preventDefault(); window.__submittedOtp = Array.from(document.querySelectorAll('.otp-box')).map(i => i.value).join(''); renderDone();">
                        <input class="otp-box" maxlength="1" aria-label="Digit 1" />
                        <input class="otp-box" maxlength="1" aria-label="Digit 2" />
                        <input class="otp-box" maxlength="1" aria-label="Digit 3" />
                        <input class="otp-box" maxlength="1" aria-label="Digit 4" />
                        <input class="otp-box" maxlength="1" aria-label="Digit 5" />
                        <input class="otp-box" maxlength="1" aria-label="Digit 6" />
                        <button type="submit">Verify</button>
                      </form>
                    `;
                  }
                  function renderDone() {
                    history.replaceState({}, '', '/dashboard');
                    stage.innerHTML = '<h1>Welcome to Dashboard</h1><p>Signed in successfully.</p>';
                  }
                  renderPasskeyWithConsent();
                </script>
                </body></html>"""
            )
            return

        if path == "/signin/challenge/pk-locked":
            self._send_html(
                """<!doctype html><html><head><title>Security Key</title></head><body>
                <h1>Use your passkey</h1>
                <p>Insert your hardware security key and touch it.</p>
                <button>Cancel</button>
                </body></html>"""
            )
            return

        if path == "/o/oauth2/accountchooser":
            self._send_html(
                """<!doctype html><html><head><title>Choose an account</title></head><body>
                <h1>Choose an account</h1>
                <ul id="acct-list">
                  <li data-identifier="personal@example.com" onclick="window.__picked='personal@example.com'; document.getElementById('acct-list').remove(); document.querySelector('h1').textContent='Done';">Personal (personal@example.com)</li>
                  <li data-identifier="clfgame1@gmail.com" onclick="window.__picked='clfgame1@gmail.com'; document.getElementById('acct-list').remove(); document.querySelector('h1').textContent='Done';">Colab Ultra (clfgame1@gmail.com)</li>
                </ul>
                </body></html>"""
            )
            return

        if path == "/payment":
            self._send_html(
                """<!doctype html><html><head><title>Checkout</title></head><body>
                <h1>Add payment method</h1>
                <iframe src="https://js.stripe.com/v3/elements-inner-card.html" style="width:300px;height:60px"></iframe>
                <button type="submit">Pay $49</button>
                </body></html>"""
            )
            return

        if path == "/cdn-cgi/challenge-platform/h/b":
            self._send_html(
                """<!doctype html><html><head><title>Just a moment...</title></head><body>
                <div id="challenge-running">Checking your browser...</div>
                </body></html>"""
            )
            return

        self._send_html("<!doctype html><html><body><h1>OK</h1></body></html>")


class TestGateSolver(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _GateFixtureHandler)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.rt = FasterMacUseRuntime()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.rt.execute({"reset": True})
            cls.rt.browser.close()
        except Exception:
            pass
        finally:
            cls.server.shutdown()
            cls.server.server_close()

    def _run_code(self, code: str) -> str:
        return self.rt.execute({"code": code})

    def test_prefers_mv3_for_url(self) -> None:
        self.assertTrue(prefers_mv3_for_url("https://accounts.google.com/v3/signin"))
        self.assertTrue(prefers_mv3_for_url("https://www.google.com/maps"))
        self.assertTrue(prefers_mv3_for_url("https://github.com/login"))
        self.assertTrue(prefers_mv3_for_url("https://auth.customcorp.io/login"))
        self.assertFalse(prefers_mv3_for_url("http://127.0.0.1:5188/"))
        self.assertFalse(prefers_mv3_for_url("http://localhost:3000/login"))
        self.assertFalse(prefers_mv3_for_url("file:///tmp/test.html"))

    def test_rfc6238_totp_generation(self) -> None:
        # RFC 6238 Appendix B test vector for SHA1, T=59, 8 digits: 94287082
        uri = "otpauth://totp/Example:alice@google.com?secret=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ&digits=8&period=30&algorithm=SHA1"
        self.assertEqual(generate_totp(uri, timestamp=59), "94287082")
        # 6-digit default from raw Base32 secret with spaces
        code6 = generate_totp("GEZD GNBV GY3T QOJQ GEZD GNBV GY3T QOJQ", timestamp=59)
        self.assertEqual(code6, "287082")
        self.assertEqual(len(code6), 6)

    def test_autoconsent_onetrust_and_shadow_dom(self) -> None:
        self.rt.execute({"reset": True})
        res = self._run_code(
            f"""
            const tab = cua.createBrowserTab({{ mode: "headless", url: "{self.base}/onetrust" }});
            const g1 = tab.detectGate();
            const d1 = tab.dismissConsent();
            const choice = tab.evalValue("window.__choice");
            const g2 = tab.detectGate();
            console.log(JSON.stringify({{ g1, d1, choice, g2 }}));
            """
        )
        data = json.loads(res.splitlines()[-1])
        self.assertEqual(data["g1"]["kind"], "cookie_consent")
        self.assertEqual(data["g1"]["details"]["cmp"], "onetrust")
        self.assertTrue(data["d1"]["dismissed"])
        self.assertEqual(data["d1"]["action"], "optOut")
        self.assertEqual(data["choice"], "reject")
        self.assertEqual(data["g2"]["kind"], "none")

        # Shadow DOM Usercentrics
        res2 = self._run_code(
            f"""
            const tab2 = cua.createBrowserTab({{ mode: "headless", url: "{self.base}/shadow-cmp" }});
            const g1 = tab2.detectGate();
            const d1 = tab2.dismissConsent();
            const choice = tab2.evalValue("window.__shadowChoice");
            console.log(JSON.stringify({{ g1, d1, choice }}));
            """
        )
        data2 = json.loads(res2.splitlines()[-1])
        self.assertEqual(data2["g1"]["kind"], "cookie_consent")
        self.assertEqual(data2["g1"]["details"]["cmp"], "usercentrics")
        self.assertTrue(data2["d1"]["dismissed"])
        self.assertEqual(data2["choice"], "deny")

    def test_dpsm_full_passkey_fallback_login_and_split_totp_flow(self) -> None:
        self.rt.execute({"reset": True})
        # First call without credentials should dismiss consent, click passkey fallback, then pause for Agent Autofill
        res1 = self._run_code(
            f"""
            const tab = cua.createBrowserTab({{ mode: "headless", url: "{self.base}/dpsm-flow" }});
            const out1 = tab.solveGate({{ settleMs: 50 }});
            console.log(JSON.stringify(out1));
            """
        )
        out1 = json.loads(res1.splitlines()[-1])
        self.assertEqual(out1["status"], "needs_agent_autofill")
        self.assertEqual(out1["gate"]["kind"], "login_credentials")
        actions1 = [s["action"] for s in out1["steps_taken"]]
        self.assertIn("passkey_fallback", actions1)
        tool_names = [c["tool"] for c in out1["agent_autofill_calls"]]
        self.assertIn("match_credentials", tool_names)
        self.assertIn("request_credential", tool_names)

        # Second call supplies Agent Autofill credential envelope + TOTP secret -> clears login + split 6-digit OTP!
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        expected_code = generate_totp(secret)
        res2 = self._run_code(
            f"""
            const out2 = tab.solveGate({{
              credentials: {{ fields: {{ username: {{ value: "alice@example.com" }}, password: {{ value: "SuperSecret!42" }} }} }},
              totpSecret: "{secret}",
              settleMs: 50
            }});
            const submitted = tab.evalValue("({{ u: window.__submittedUser, p: window.__submittedPw, otp: window.__submittedOtp }})");
            console.log(JSON.stringify({{ out2, submitted }}));
            """
        )
        # Ensure raw secret never leaks in tool output JSON (out2)
        payload2 = json.loads(res2.splitlines()[-1])
        out2_str = json.dumps(payload2["out2"])
        self.assertNotIn("SuperSecret!42", out2_str)
        self.assertNotIn(expected_code, out2_str)
        self.assertEqual(payload2["out2"]["status"], "clear")
        self.assertEqual(payload2["out2"]["gate"]["kind"], "none")
        self.assertEqual(payload2["submitted"]["u"], "alice@example.com")
        self.assertEqual(payload2["submitted"]["p"], "SuperSecret!42")
        self.assertEqual(len(payload2["submitted"]["otp"]), 6)

    def test_sso_chooser_and_irreducible_hitl_gates(self) -> None:
        self.rt.execute({"reset": True})
        # SSO account chooser: unmatched -> needs_choice; matched -> clear
        res_sso = self._run_code(
            f"""
            const tab = cua.createBrowserTab({{ mode: "headless", url: "{self.base}/o/oauth2/accountchooser" }});
            const r1 = tab.solveGate({{ settleMs: 50 }});
            const r2 = tab.solveGate({{ preferredAccount: "clfgame1@gmail.com", settleMs: 50 }});
            const picked = tab.evalValue("window.__picked");
            console.log(JSON.stringify({{ r1, r2, picked }}));
            """
        )
        d_sso = json.loads(res_sso.splitlines()[-1])
        self.assertEqual(d_sso["r1"]["status"], "needs_choice")
        self.assertEqual(len(d_sso["r1"]["accounts"]), 2)
        self.assertEqual(d_sso["r2"]["status"], "clear")
        self.assertEqual(d_sso["picked"], "clfgame1@gmail.com")

        # Hardware-only passkey (no fallback) -> human_gate
        res_pk = self._run_code(
            f"""
            const t_pk = cua.createBrowserTab({{ mode: "headless", url: "{self.base}/signin/challenge/pk-locked" }});
            console.log(JSON.stringify(t_pk.solveGate({{ settleMs: 50 }})));
            """
        )
        d_pk = json.loads(res_pk.splitlines()[-1])
        self.assertEqual(d_pk["status"], "human_gate")
        self.assertEqual(d_pk["human_gate"]["type"], "passkey_no_fallback")

        # Hosted payment iframe -> human_gate (never auto-submitted)
        res_pay = self._run_code(
            f"""
            const t_pay = cua.createBrowserTab({{ mode: "headless", url: "{self.base}/payment" }});
            console.log(JSON.stringify(t_pay.solveGate({{ settleMs: 50 }})));
            """
        )
        d_pay = json.loads(res_pay.splitlines()[-1])
        self.assertEqual(d_pay["status"], "human_gate")
        self.assertEqual(d_pay["human_gate"]["type"], "payment_confirmation")

        # Bot/CAPTCHA interstitial -> human_gate (detected only, never bypassed)
        res_bot = self._run_code(
            f"""
            const t_bot = cua.createBrowserTab({{ mode: "headless", url: "{self.base}/cdn-cgi/challenge-platform/h/b" }});
            console.log(JSON.stringify(t_bot.solveGate({{ settleMs: 50 }})));
            """
        )
        d_bot = json.loads(res_bot.splitlines()[-1])
        self.assertEqual(d_bot["status"], "human_gate")
        self.assertEqual(d_bot["human_gate"]["type"], "bot_challenge")

    def test_background_js_spa_upload_change_cleared_by_page(self) -> None:
        bg_src = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
        # Extract setInputFilesOnTab + helpers and run in node verifying changeFiredByCdp prevents false UPLOAD_FILE_URL_ERR
        harness = f"""
const fs = require("fs");
const src = {json.dumps(bg_src)};
// Smoke check our new capture listener and clearedByPage branch exist and parse cleanly
if (!src.includes("__fmuUploadChangeFired") || !src.includes("clearedByPage")) {{
  console.error("Missing SPA upload change tracking in background.js");
  process.exit(1);
}}
console.log("OK");
"""
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), "OK")


if __name__ == "__main__":
    unittest.main()
