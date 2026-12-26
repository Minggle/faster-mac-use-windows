# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Unit tests for native Option A report_issue (schema, sanitizer, diagnostics, MCP, CLI, skills)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest

from fmu import __version__, cli
from fmu.issue_report import (
    AGENT_REPORT_LABEL,
    GITHUB_ISSUES_NEW_URL,
    GITHUB_REPO,
    ISSUE_CATEGORIES,
    ISSUE_LIMITS,
    MAX_GITHUB_ISSUE_URL_CHARS,
    MAX_PAYLOAD_BYTES,
    IssueReportValidationError,
    build_github_issue_url,
    collect_redacted_diagnostics,
    detect_sensitive_data,
    handle_report_issue,
    parse_issue_report_input,
    redact_home_paths,
)
from fmu.mcp_schema import MCP_TOOLS, REPORT_ISSUE_TOOL_SCHEMA

ROOT = Path(__file__).resolve().parents[1]


def _make_proc(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["gh"], returncode=returncode, stdout=stdout, stderr=stderr)


class TestSchemaValidation:
    def test_valid_payloads_all_categories_and_defaults(self) -> None:
        for category in ISSUE_CATEGORIES:
            parsed = parse_issue_report_input(
                {
                    "category": category,
                    "title": f"  Issue for {category}  ",
                    "description": "  Calling tab.click('@u1') on macOS 15.3.1 (2026-12-24) timed out after 5000ms.  ",
                    "toolName": "  cua  ",
                }
            )
            assert parsed.category == category
            assert parsed.title == f"Issue for {category}"
            assert parsed.tool_name == "cua"
            assert parsed.version == __version__
            assert parsed.redacted_diagnostics is None
            assert parsed.confirmed_by_user is False

    def test_allows_harmless_technical_tokens(self) -> None:
        parsed = parse_issue_report_input(
            {
                "category": "wrong_behavior",
                "title": "MV3 bridge ws://127.0.0.1:19222/ext disconnect on 2026-12-24",
                "description": (
                    "Using v1.0.3 on macOS 15.3.1, tab.click('@u12') and app.click('@a6') "
                    "on https://example.com/home/dashboard returned error after 84.5 ms. "
                    "Last 4 digits 1008, config at ~/.fmu/extension. "
                    "Bearer authorization failed and Cookie headers are blocked by CORS."
                ),
                "version": "1.0.3",
                "redactedDiagnostics": "fmu_version: 1.0.3\npath: ~/.fmu/extension",
            }
        )
        assert parsed.version == "1.0.3"
        assert parsed.redacted_diagnostics == "fmu_version: 1.0.3\npath: ~/.fmu/extension"

    @pytest.mark.parametrize(
        ("payload", "expected_field"),
        [
            ("not-a-dict", "payload"),
            ({"category": "invalid", "title": "Valid title", "description": "Valid description text."}, "category"),
            ({"category": "bug", "title": "ab", "description": "Valid description text."}, "title"),
            ({"category": "bug", "title": "   ", "description": "Valid description text."}, "title"),
            (
                {"category": "bug", "title": "a" * (ISSUE_LIMITS["titleMax"] + 1), "description": "Valid description text."},
                "title",
            ),
            ({"category": "bug", "title": "Line 1\nLine 2", "description": "Valid description text."}, "title"),
            ({"category": "bug", "title": "Valid title", "description": "short"}, "description"),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "x" * (ISSUE_LIMITS["descriptionMax"] + 1),
                },
                "description",
            ),
            (
                {"category": "bug", "title": "Valid title", "description": "Has null\x00byte in body"},
                "description",
            ),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "Valid description text.",
                    "toolName": "t" * (ISSUE_LIMITS["toolNameMax"] + 1),
                },
                "toolName",
            ),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "Valid description text.",
                    "toolName": "line1\nline2",
                },
                "toolName",
            ),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "Valid description text.",
                    "version": "v" * (ISSUE_LIMITS["versionMax"] + 1),
                },
                "version",
            ),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "Valid description text.",
                    "redactedDiagnostics": "d" * (ISSUE_LIMITS["redactedDiagnosticsMax"] + 1),
                },
                "redactedDiagnostics",
            ),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "Valid description text.",
                    "confirmedByUser": "true",
                },
                "confirmedByUser",
            ),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "Valid description text.",
                    "confirmedByUser": 1,
                },
                "confirmedByUser",
            ),
            (
                {
                    "category": "bug",
                    "title": "Valid title",
                    "description": "Valid description text.",
                    "confirmed_by_user": True,
                },
                "confirmed_by_user",
            ),
        ],
    )
    def test_rejects_invalid_schema_inputs(self, payload: object, expected_field: str) -> None:
        with pytest.raises(IssueReportValidationError) as exc_info:
            parse_issue_report_input(payload)
        err = exc_info.value
        assert err.code == "VALIDATION_ERROR"
        assert err.field == expected_field
        assert err.to_dict()["ok"] is False

    def test_rejects_payload_over_16kib(self) -> None:
        oversized = {
            "category": "bug",
            "title": "Oversized payload test",
            "description": "a" * (MAX_PAYLOAD_BYTES + 100),
        }
        with pytest.raises(IssueReportValidationError) as exc_info:
            parse_issue_report_input(oversized)
        assert exc_info.value.field == "payload"
        assert str(MAX_PAYLOAD_BYTES) in exc_info.value.message


class TestBoundarySanitizer:
    @pytest.mark.parametrize(
        ("sample", "secret_fragment"),
        [
            ("-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA", "MIIEpAIBAAKCAQEA"),
            ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk", "b3BlbnNzaC1rZXk"),
            ("postgres://admin:supersecret@db.example.com:5432/prod", "supersecret"),
            ("redis://default:r3d1sPass@127.0.0.1:6379/0", "r3d1sPass"),
            ("mongodb+srv://svc:p4ssw0rd@cluster0.example.net/app", "p4ssw0rd"),
            ("Authorization: Bearer tok_9876543210abcdef", "tok_9876543210abcdef"),
            ("Header Bearer abcdef1234567890xyz", "abcdef1234567890xyz"),
            ("Cookie: session_id=abc123def456; theme=dark", "abc123def456"),
            ("Set-Cookie: auth_sid=xyz987654; HttpOnly", "xyz987654"),
            ("OpenAI key sk-proj-abcdefghijklmnopqrstuvwxyz1234", "abcdefghijklmnopqrstuvwxyz1234"),
            ("Stripe key sk_live_1234567890abcdef", "1234567890abcdef"),
            ("GitHub PAT ghp_1234567890abcdefghij1234567890abcdef", "ghp_1234567890"),
            ("Fine-grained github_pat_1234567890abcdef_1234567890", "github_pat_1234567890"),
            ("AWS key AKIAIOSFODNN7EXAMPLE in env", "AKIAIOSFODNN7EXAMPLE"),
            ("Slack token xoxb-123456789012-abcdefghij", "xoxb-123456789012"),
            (
                "JWT eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
                "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
            ),
            ("Contact alice.smith@example.com for repro", "alice.smith@example.com"),
            ("User SSN 123-45-6789 appeared in form", "123-45-6789"),
            ("Card 4111-1111-1111-1111 failed autofill", "4111-1111-1111-1111"),
            ("Amex PAN 3782 822463 10005 on checkout", "3782 822463 10005"),
            ("Account 5425233430109903 rejected", "5425233430109903"),
            ("Call (415) 555-0199 for support", "415"),
            ("Phone 415-555-0199 failed validation", "415-555-0199"),
            ("Intl +1-415-555-0199 in profile", "+1-415-555-0199"),
            ("China mobile +86 138 0013 8000 in input", "138 0013 8000"),
            ("Mobile 138-0013-8000 in form", "138-0013-8000"),
            ("Trace saved at /Users/alice/projects/demo", "/Users/alice"),
            ("Opened file:///Users/alice/test.html", "/Users/alice"),
            ("Config at /home/bob/.fmu/prefs.json", "/home/bob"),
            (r"Windows path C:\Users\charlie\AppData\Local", r"C:\Users\charlie"),
        ],
    )
    def test_hard_rejects_sensitive_data_without_echoing_secret(
        self, sample: str, secret_fragment: str
    ) -> None:
        assert detect_sensitive_data(sample) is not None
        with pytest.raises(IssueReportValidationError) as exc_info:
            parse_issue_report_input(
                {
                    "category": "bug",
                    "title": "Sanitizer boundary check",
                    "description": sample,
                }
            )
        err = exc_info.value
        assert err.code == "VALIDATION_ERROR"
        assert err.field == "description"
        assert err.detected is not None
        assert secret_fragment not in err.message

    @pytest.mark.parametrize("field_name", ["title", "toolName", "version", "redactedDiagnostics"])
    def test_sanitizer_enforced_across_every_field(self, field_name: str) -> None:
        payload = {
            "category": "bug",
            "title": "Clean issue title",
            "description": "Clean reproduction steps with zero sensitive data.",
            field_name: "/Users/alice/secret" if field_name != "version" else "1.0.3-alice@example.com",
        }
        with pytest.raises(IssueReportValidationError) as exc_info:
            parse_issue_report_input(payload)
        assert exc_info.value.field == field_name
        assert exc_info.value.detected is not None


class TestDiagnosticsAutoRedaction:
    def test_redact_home_paths_all_platforms(self) -> None:
        raw = (
            "mac=/Users/alice/Project/fmu "
            "linux=/home/bob/.fmu/extension "
            r"win=C:\Users\charlie\AppData\fmu "
            "custom=/tmp/custom-home/logs"
        )
        redacted = redact_home_paths(raw, home_dir=Path("/tmp/custom-home"))
        assert "/Users/alice" not in redacted
        assert "/home/bob" not in redacted
        assert r"C:\Users\charlie" not in redacted
        assert "/tmp/custom-home" not in redacted
        assert "~/Project/fmu" in redacted
        assert "~/.fmu/extension" in redacted
        assert "~/AppData\\fmu" in redacted
        assert "~/logs" in redacted
        assert detect_sensitive_data(redacted) is None

    def test_collect_redacted_diagnostics_clean_and_bounded(self, tmp_path: Path) -> None:
        fake_home = tmp_path / "home"
        (fake_home / ".fmu" / "extension").mkdir(parents=True)
        (fake_home / ".fmu" / "extension" / "manifest.json").write_text("{}", encoding="utf-8")

        diag = collect_redacted_diagnostics(
            home_dir=fake_home,
            socket_path=str(tmp_path / "nonexistent.sock"),
            extra_lines=[f"doctor_note: {fake_home}/extra", "/Users/someone/leak"],
        )
        assert len(diag) <= ISSUE_LIMITS["redactedDiagnosticsMax"]
        assert f"fmu_version: {__version__}" in diag
        assert "extension_installed: true (~/.fmu/extension)" in diag
        assert str(fake_home) not in diag
        assert "/Users/" not in diag
        assert detect_sensitive_data(diag) is None


class TestTwoStepConfirmation:
    def test_default_unconfirmed_returns_draft_ready_never_runs_gh_create(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return _make_proc(returncode=0, stdout="Logged in to github.com")

        res = handle_report_issue(
            {
                "category": "bug",
                "title": "tab.diff() misses dynamically added row",
                "description": "When a table row is inserted via Shadow DOM, tab.diff() omits the new @uid.",
                "toolName": "cua",
            },
            diagnostics_collector=lambda: f"fmu_version: {__version__}\nos: macOS 15.3 (arm64)",
            which_fn=lambda _: "/usr/local/bin/gh",
            run_fn=fake_run,
        )
        assert res["ok"] is True
        assert res["status"] == "draft_ready"
        assert res["confirmedByUser"] is False
        assert res["canSubmitViaGh"] is True
        assert res["urlTruncated"] is False
        assert calls == [["/usr/local/bin/gh", "auth", "status"]]

        parsed_url = urlparse(res["githubIssueUrl"])
        assert f"{parsed_url.scheme}://{parsed_url.netloc}{parsed_url.path}" == GITHUB_ISSUES_NEW_URL
        qs = parse_qs(parsed_url.query)
        assert qs["title"] == ["tab.diff() misses dynamically added row"]
        assert qs["labels"] == [f"{AGENT_REPORT_LABEL},bug"]
        assert "Shadow DOM" in qs["body"][0]
        assert res["draft"]["repository"] == GITHUB_REPO
        assert res["draft"]["labels"] == [AGENT_REPORT_LABEL, "bug"]

    def test_url_capped_at_6000_chars_with_markdown_fallback(self) -> None:
        long_desc = "Step reproduction line with special chars & symbols = 100%. " * 60
        long_diag = "diag_line=ok&value=123\n" * 80
        res = handle_report_issue(
            {
                "category": "compatibility",
                "title": "Long compatibility trace exceeds URL query cap",
                "description": long_desc[:3900],
                "redactedDiagnostics": long_diag[:1900],
            },
            which_fn=lambda _: None,
        )
        assert res["status"] == "draft_ready"
        assert res["urlTruncated"] is True
        assert len(res["githubIssueUrl"]) <= MAX_GITHUB_ISSUE_URL_CHARS
        assert res["markdownFallback"] == res["draft"]["body"]
        assert "Truncated to fit GitHub URL limit" in parse_qs(urlparse(res["githubIssueUrl"]).query)["body"][0]

    def test_build_github_issue_url_respects_custom_cap(self) -> None:
        url, truncated = build_github_issue_url(
            "Title",
            "Body " * 500,
            ["agent-report", "bug"],
            max_url_chars=500,
        )
        assert truncated is True
        assert len(url) <= 500

    def test_confirmed_submits_via_authenticated_gh(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[1:3] == ["auth", "status"]:
                return _make_proc(returncode=0, stdout="Logged in")
            if cmd[1:3] == ["issue", "create"]:
                return _make_proc(
                    returncode=0,
                    stdout="https://github.com/lifan-builds/faster-mac-use/issues/429\n",
                )
            raise AssertionError(f"Unexpected command: {cmd}")

        res = handle_report_issue(
            {
                "category": "missing_feature",
                "title": "Support Safari tab group filtering",
                "description": "Add optional filter for Safari tab groups in native app mode.",
                "confirmedByUser": True,
            },
            diagnostics_collector=lambda: f"fmu_version: {__version__}",
            which_fn=lambda _: "/opt/homebrew/bin/gh",
            run_fn=fake_run,
        )
        assert res["ok"] is True
        assert res["status"] == "submitted"
        assert res["confirmedByUser"] is True
        assert res["canSubmitViaGh"] is True
        assert res["issueUrl"] == "https://github.com/lifan-builds/faster-mac-use/issues/429"
        assert res["issueNumber"] == 429
        assert calls[1][:5] == ["/opt/homebrew/bin/gh", "issue", "create", "--repo", GITHUB_REPO]
        assert "--label" in calls[1]
        assert "agent-report" in calls[1]
        assert "missing_feature" in calls[1]

    def test_confirmed_retries_without_labels_when_label_missing(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[1:3] == ["auth", "status"]:
                return _make_proc(returncode=0)
            if "--label" in cmd:
                return _make_proc(returncode=1, stderr="could not add label: 'agent-report' not found")
            return _make_proc(returncode=0, stdout="https://github.com/lifan-builds/faster-mac-use/issues/430\n")

        res = handle_report_issue(
            {
                "category": "docs",
                "title": "Clarify extension reload steps",
                "description": "Document that unpacked extension reloads require fmu reloadExtension.",
                "confirmedByUser": True,
            },
            diagnostics_collector=lambda: f"fmu_version: {__version__}",
            which_fn=lambda _: "/opt/homebrew/bin/gh",
            run_fn=fake_run,
        )
        assert res["status"] == "submitted"
        assert res["issueNumber"] == 430
        assert len(calls) == 3
        assert "--label" not in calls[2]

    def test_confirmed_unauthenticated_gh_returns_url_cleanly(self) -> None:
        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            assert cmd[1:3] == ["auth", "status"]
            return _make_proc(returncode=1, stderr="You are not logged into any GitHub hosts.")

        res = handle_report_issue(
            {
                "category": "other",
                "title": "Manual submission fallback test",
                "description": "Verify confirmedByUser=true returns githubIssueUrl when gh is unauthenticated.",
                "confirmedByUser": True,
            },
            diagnostics_collector=lambda: f"fmu_version: {__version__}",
            which_fn=lambda _: "/opt/homebrew/bin/gh",
            run_fn=fake_run,
        )
        assert res["ok"] is True
        assert res["status"] == "manual_submission_required"
        assert res["canSubmitViaGh"] is False
        assert res["githubIssueUrl"].startswith(GITHUB_ISSUES_NEW_URL)
        assert "gh auth login" in res["message"]

    def test_confirmed_gh_missing_returns_url_cleanly(self) -> None:
        res = handle_report_issue(
            {
                "category": "bug",
                "title": "Missing gh binary fallback",
                "description": "Verify missing gh binary returns manual_submission_required with githubIssueUrl.",
                "confirmedByUser": True,
            },
            diagnostics_collector=lambda: f"fmu_version: {__version__}",
            which_fn=lambda _: None,
        )
        assert res["ok"] is True
        assert res["status"] == "manual_submission_required"
        assert res["canSubmitViaGh"] is False
        assert res["githubIssueUrl"].startswith(GITHUB_ISSUES_NEW_URL)


class TestMcpExposureAndCliParity:
    def test_mcp_schema_annotations_and_isolation(self) -> None:
        assert [t["name"] for t in MCP_TOOLS] == ["cua", "report_issue"]
        assert REPORT_ISSUE_TOOL_SCHEMA["annotations"] == {
            "title": "Report Faster Mac Use Issue",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        }
        input_schema = REPORT_ISSUE_TOOL_SCHEMA["inputSchema"]
        assert isinstance(input_schema, dict)
        assert input_schema["additionalProperties"] is False
        assert set(input_schema["required"]) == {
            "category",
            "title",
            "description",
        }

    def test_serve_mcp_exposes_and_executes_report_issue_isolated_from_daemon(self) -> None:
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "report_issue",
                    "arguments": {
                        "category": "bug",
                        "title": "MCP draft_ready flow",
                        "description": "Calling report_issue over MCP should return draft_ready by default.",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "report_issue",
                    "arguments": {
                        "category": "bug",
                        "title": "Leaked secret test",
                        "description": "Token sk-proj-abcdefghijklmnopqrstuvwxyz1234 leaked here.",
                    },
                },
            },
        ]
        fake_in = io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n")
        fake_out = io.StringIO()

        with (
            mock.patch.object(sys, "stdin", fake_in),
            mock.patch.object(sys, "stdout", fake_out),
            mock.patch.object(cli, "execute_via_daemon", side_effect=AssertionError("daemon must not be called")),
            mock.patch("fmu.issue_report.shutil.which", return_value=None),
        ):
            cli.serve_mcp()

        replies = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
        assert len(replies) == 3

        tool_names = [t["name"] for t in replies[0]["result"]["tools"]]
        assert tool_names == ["cua", "report_issue"]

        assert replies[1]["result"]["isError"] is False
        draft_payload = json.loads(replies[1]["result"]["content"][0]["text"])
        assert draft_payload["status"] == "draft_ready"
        assert draft_payload["githubIssueUrl"].startswith(GITHUB_ISSUES_NEW_URL)

        assert replies[2]["result"]["isError"] is True
        err_payload = json.loads(replies[2]["result"]["content"][0]["text"])
        assert err_payload["ok"] is False
        assert err_payload["error"]["code"] == "VALIDATION_ERROR"
        assert err_payload["error"]["field"] == "description"

    def test_cli_report_issue_json_and_rejection_parity(self, capsys: pytest.CaptureFixture[str]) -> None:
        with mock.patch("fmu.issue_report.shutil.which", return_value=None):
            rc_ok = cli._run_report_issue_cli(
                [
                    "--category",
                    "bug",
                    "--title",
                    "CLI parity draft check",
                    "--description",
                    "Verify fmu report-issue --json returns draft_ready payload cleanly.",
                    "--tool-name",
                    "fmu opencli",
                    "--json",
                ]
            )
        assert rc_ok == 0
        out_ok = json.loads(capsys.readouterr().out)
        assert out_ok["status"] == "draft_ready"
        assert out_ok["draft"]["toolName"] == "fmu opencli"
        assert out_ok["canSubmitViaGh"] is False

        with mock.patch("fmu.issue_report.shutil.which", return_value=None):
            rc_bad = cli._run_report_issue_cli(
                [
                    "--category",
                    "bug",
                    "--title",
                    "CLI sanitizer fail-fast",
                    "--description",
                    "Home path /Users/alice/private should be rejected.",
                    "--json",
                ]
            )
        assert rc_bad == 1
        out_bad = json.loads(capsys.readouterr().out)
        assert out_bad["ok"] is False
        assert out_bad["error"]["code"] == "VALIDATION_ERROR"
        assert out_bad["error"]["field"] == "description"
        assert out_bad["error"]["detected"] == "raw home directory path"

    def test_cli_report_issue_confirmed_via_mocked_gh(self, capsys: pytest.CaptureFixture[str]) -> None:
        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            if cmd[1:3] == ["auth", "status"]:
                return _make_proc(returncode=0)
            return _make_proc(returncode=0, stdout="https://github.com/lifan-builds/faster-mac-use/issues/501\n")

        with (
            mock.patch("fmu.issue_report.shutil.which", return_value="/usr/local/bin/gh"),
            mock.patch("fmu.issue_report.subprocess.run", side_effect=fake_run),
        ):
            rc = cli._run_report_issue_cli(
                [
                    "--category",
                    "docs",
                    "--title",
                    "CLI confirmed submit test",
                    "--description",
                    "Confirm --confirmed-by-user submits via authenticated gh CLI.",
                    "--confirmed-by-user",
                    "--json",
                ]
            )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "submitted"
        assert payload["issueNumber"] == 501

    def test_bin_fmu_report_issue_subprocess_smoke(self) -> None:
        fmu_bin = str(ROOT / "bin" / "fmu")
        proc = subprocess.run(
            [
                fmu_bin,
                "report-issue",
                "--category",
                "bug",
                "--title",
                "Subprocess CLI smoke test",
                "--description",
                "Verify ./bin/fmu report-issue --json executes offline and returns draft_ready.",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        data = json.loads(proc.stdout)
        assert data["ok"] is True
        assert data["status"] == "draft_ready"
        assert data["githubIssueUrl"].startswith(GITHUB_ISSUES_NEW_URL)


class TestSkillsGuidance:
    def test_all_public_skills_and_bundled_copies_document_report_issue(self) -> None:
        skill_files = [
            ROOT / "skills" / "browser-routing" / "SKILL.md",
            ROOT / ".agents" / "skills" / "browser-routing" / "SKILL.md",
            ROOT / "src" / "fmu" / "bundle" / "skills" / "browser-routing" / "SKILL.md",
            ROOT / "skills" / "mac-background-use" / "SKILL.md",
            ROOT / "skills" / "website-to-cli" / "SKILL.md",
            ROOT / "skills" / "zero-token-web-qa" / "SKILL.md",
        ]
        for path in skill_files:
            text = path.read_text(encoding="utf-8")
            assert "report_issue" in text, path
            assert "confirmedByUser" in text, path
            assert "secrets" in text.lower() and "pii" in text.lower(), path
            assert "/Users/" not in text, path

        br_texts = [p.read_text(encoding="utf-8") for p in skill_files[:3]]
        assert br_texts[0] == br_texts[1] == br_texts[2]
