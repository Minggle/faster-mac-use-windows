# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Local-first Option A issue reporting with fail-fast boundary sanitization and two-step confirmation."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.util import find_spec
import json
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
from typing import Any, Callable, Sequence
from urllib.parse import quote, urlencode

from fmu import __version__

GITHUB_REPO = "lifan-builds/faster-mac-use"
GITHUB_ISSUES_NEW_URL = f"https://github.com/{GITHUB_REPO}/issues/new"
AGENT_REPORT_LABEL = "agent-report"

MAX_PAYLOAD_BYTES = 16 * 1024
MAX_GITHUB_ISSUE_URL_CHARS = 6000

ISSUE_CATEGORIES: tuple[str, ...] = (
    "bug",
    "wrong_behavior",
    "missing_feature",
    "compatibility",
    "docs",
    "other",
)

ISSUE_LIMITS: dict[str, int] = {
    "titleMin": 3,
    "titleMax": 160,
    "descriptionMin": 10,
    "descriptionMax": 4000,
    "toolNameMax": 80,
    "versionMax": 40,
    "redactedDiagnosticsMax": 2000,
}

ALLOWED_INPUT_KEYS: frozenset[str] = frozenset(
    {
        "category",
        "title",
        "description",
        "toolName",
        "version",
        "redactedDiagnostics",
        "confirmedByUser",
    }
)

_SINGLE_LINE_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MULTILINE_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_SENSITIVE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private key material",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.IGNORECASE),
    ),
    (
        "credentialed connection URI",
        re.compile(
            r"(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|rediss?|amqps?|mssql|oracle|clickhouse|https?|ftps?|socks5h?)://[^\s/:@]+:[^\s/@]+@",
            re.IGNORECASE,
        ),
    ),
    (
        "Bearer authorization header or token",
        re.compile(
            r"(?:Authorization\s*:\s*Bearer\s+\S{6,}|\bBearer\s+(?:(?=[A-Za-z0-9._~+/-]*[\d._~+/-])[A-Za-z0-9._~+/-]{8,}|[A-Za-z0-9._~+/-]{20,})=*)",
            re.IGNORECASE,
        ),
    ),
    (
        "Cookie header",
        re.compile(
            r"(?:^|[\s,{(\"'])(?:Set-)?Cookie\s*:\s*[A-Za-z0-9_.-]+=[^\s;,\"']+",
            re.IGNORECASE,
        ),
    ),
    (
        "API key or access token",
        re.compile(
            r"\b(?:"
            r"sk-(?:proj-|live-|test-|ant-|or-v1-)?[A-Za-z0-9_-]{16,}|"
            r"sk_(?:live|test)_[A-Za-z0-9]{12,}|"
            r"gh[pousr]_[A-Za-z0-9]{16,}|"
            r"github_pat_[A-Za-z0-9_]{16,}|"
            r"(?:AKIA|ASIA)[0-9A-Z]{16}|"
            r"xox[baprs]-[A-Za-z0-9-]{10,}|"
            r"AIza[0-9A-Za-z_-]{35}"
            r")\b"
        ),
    ),
    (
        "JWT token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]{4,})?\b"),
    ),
    (
        "Social Security Number",
        re.compile(r"(?<![A-Za-z0-9-])\d{3}-\d{2}-\d{4}(?![A-Za-z0-9-])"),
    ),
    (
        "email address",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "raw home directory path",
        re.compile(
            r"(?<![A-Za-z0-9._-])"
            r"(?:/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+|(?i:[A-Za-z]:\\Users\\[A-Za-z0-9._-]+))"
            r"(?=$|[/\\\s\"'`),;:\]])"
        ),
    ),
)

_CARD_OR_ACCOUNT_RE = re.compile(r"(?<![A-Za-z0-9])\d(?:[ -]?\d){12,18}(?![A-Za-z0-9])")
_PHONE_PARENS_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\+?1[-.\s]?)?\(\d{3}\)[-.\s]?\d{3}[-.\s]?\d{4}(?![A-Za-z0-9])"
)
_PHONE_NANP_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:\+?1[-.\s])?\d{3}[-.\s]\d{3}[-.\s]\d{4}(?![A-Za-z0-9-])"
)
_PHONE_INTL_RE = re.compile(
    r"(?<![A-Za-z0-9])\+[1-9]\d{0,2}(?:[-.\s]?\(?\d{1,4}\)?){2,5}(?![A-Za-z0-9])"
)
_PHONE_CN_MOBILE_RE = re.compile(
    r"(?<![A-Za-z0-9-])1[3-9]\d[-.\s]?\d{4}[-.\s]?\d{4}(?![A-Za-z0-9-])"
)

_HOME_DIR_REDACT_RE = re.compile(
    r"(?<![A-Za-z0-9._-])"
    r"(?:/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+|(?i:[A-Za-z]:\\Users\\[A-Za-z0-9._-]+))"
    r"(?:[/\\])?"
)
_ISSUE_URL_NUMBER_RE = re.compile(r"/issues/(\d+)\b")

_URL_TRUNCATION_NOTE = (
    "\n\n> [Truncated to fit GitHub URL limit; copy full markdown from draft.body]"
)


class IssueReportValidationError(ValueError):
    """Structured fail-fast validation error raised at the report_issue boundary."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "VALIDATION_ERROR",
        field: str | None = None,
        detected: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.detected = detected

    def to_dict(self) -> dict[str, Any]:
        err: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.field is not None:
            err["field"] = self.field
        if self.detected is not None:
            err["detected"] = self.detected
        return {"ok": False, "error": err}


@dataclass(frozen=True)
class ValidatedIssueReport:
    category: str
    title: str
    description: str
    version: str
    confirmed_by_user: bool
    tool_name: str | None = None
    redacted_diagnostics: str | None = None


def detect_sensitive_data(text: str) -> str | None:
    """Detect secrets, credentials, PII, or raw home paths without mutating input."""
    for label, pattern in _SENSITIVE_RULES:
        if pattern.search(text):
            return label

    for match in _CARD_OR_ACCOUNT_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19:
            return "payment card or account number"

    if _PHONE_PARENS_RE.search(text) or _PHONE_NANP_RE.search(text) or _PHONE_CN_MOBILE_RE.search(text):
        return "phone number"

    for match in _PHONE_INTL_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 7 <= len(digits) <= 15:
            return "phone number"

    return None


def _assert_clean_field(field_name: str, value: str) -> None:
    detected = detect_sensitive_data(value)
    if detected is not None:
        raise IssueReportValidationError(
            f"Field '{field_name}' appears to contain {detected}. "
            "Remove all secrets, PII, and raw home paths before reporting.",
            field=field_name,
            detected=detected,
        )


def redact_home_paths(text: str, *, home_dir: Path | str | None = None) -> str:
    """Replace local home directory paths with ~/ for auto-collected diagnostics."""
    out = text
    resolved_home = str(home_dir if home_dir is not None else Path.home()).rstrip("/\\")
    if len(resolved_home) > 1:
        for sep in ("/", "\\"):
            out = out.replace(resolved_home + sep, "~/")
        out = out.replace(resolved_home, "~/")
    out = _HOME_DIR_REDACT_RE.sub("~/", out)
    return out.replace("~//", "~/")


def _can_connect_socket(socket_path: str) -> bool:
    if not Path(socket_path).exists():
        return False
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.15)
        sock.connect(socket_path)
        return True
    except OSError:
        return False
    finally:
        sock.close()


def collect_redacted_diagnostics(
    *,
    home_dir: Path | None = None,
    socket_path: str = "/tmp/fmu-runtime.sock",
    extra_lines: Sequence[str] | None = None,
) -> str:
    """Collect fast, read-only OS/version/doctor diagnostics with home dirs redacted to ~/."""
    resolved_home = home_dir or Path.home()
    ext_dir = resolved_home / ".fmu" / "extension"
    ext_installed = (ext_dir / "manifest.json").is_file()
    sys_name = platform.system()
    if sys_name == "Darwin":
        mac_ver = platform.mac_ver()[0] or platform.release()
        os_desc = f"macOS {mac_ver} ({platform.machine()})"
    else:
        os_desc = f"{sys_name} {platform.release()} ({platform.machine()})"

    pkg_file = str(Path(__file__).resolve())
    lines = [
        f"fmu_version: {__version__}",
        f"os: {os_desc}",
        f"python: {platform.python_version()}",
        f"daemon_running: {str(_can_connect_socket(socket_path)).lower()}",
        f"extension_installed: {str(ext_installed).lower()} ({ext_dir})",
        f"playwright_installed: {str(find_spec('playwright') is not None).lower()}",
        f"package_path: {pkg_file}",
    ]
    if extra_lines:
        lines.extend(str(item) for item in extra_lines if item)

    sanitized = redact_home_paths("\n".join(lines), home_dir=resolved_home).strip()
    max_len = ISSUE_LIMITS["redactedDiagnosticsMax"]
    if len(sanitized) > max_len:
        sanitized = sanitized[: max_len - 3].rstrip() + "..."
    _assert_clean_field("redactedDiagnostics", sanitized)
    return sanitized


def parse_issue_report_input(raw: Any) -> ValidatedIssueReport:
    """Parse and validate external report_issue payloads once at the MCP/CLI boundary."""
    if not isinstance(raw, dict):
        raise IssueReportValidationError(
            "Issue report payload must be a JSON object.",
            field="payload",
        )

    try:
        serialized = json.dumps(raw, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise IssueReportValidationError(
            f"Issue report payload must be JSON-serializable: {exc}",
            field="payload",
        ) from exc

    if len(serialized.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise IssueReportValidationError(
            f"Issue report payload exceeds maximum size of {MAX_PAYLOAD_BYTES} bytes.",
            field="payload",
        )

    unknown = sorted(set(raw.keys()) - ALLOWED_INPUT_KEYS)
    if unknown:
        raise IssueReportValidationError(
            f"Unknown field(s): {', '.join(unknown)}.",
            field=unknown[0],
        )

    category = raw.get("category")
    if not isinstance(category, str) or category not in ISSUE_CATEGORIES:
        raise IssueReportValidationError(
            f"category must be one of: {', '.join(ISSUE_CATEGORIES)}.",
            field="category",
        )

    raw_title = raw.get("title")
    if not isinstance(raw_title, str):
        raise IssueReportValidationError("title must be a string.", field="title")
    title = raw_title.strip()
    if len(title) < ISSUE_LIMITS["titleMin"] or len(title) > ISSUE_LIMITS["titleMax"]:
        raise IssueReportValidationError(
            f"title must be between {ISSUE_LIMITS['titleMin']} and {ISSUE_LIMITS['titleMax']} characters.",
            field="title",
        )
    if _SINGLE_LINE_CONTROL_RE.search(title):
        raise IssueReportValidationError(
            "title must be a single line without control characters.",
            field="title",
        )

    raw_desc = raw.get("description")
    if not isinstance(raw_desc, str):
        raise IssueReportValidationError("description must be a string.", field="description")
    description = raw_desc.strip()
    if (
        len(description) < ISSUE_LIMITS["descriptionMin"]
        or len(description) > ISSUE_LIMITS["descriptionMax"]
    ):
        raise IssueReportValidationError(
            f"description must be between {ISSUE_LIMITS['descriptionMin']} and {ISSUE_LIMITS['descriptionMax']} characters.",
            field="description",
        )
    if _MULTILINE_CONTROL_RE.search(description):
        raise IssueReportValidationError(
            "description contains invalid control characters.",
            field="description",
        )

    tool_name: str | None = None
    if "toolName" in raw and raw["toolName"] is not None:
        raw_tool = raw["toolName"]
        if not isinstance(raw_tool, str):
            raise IssueReportValidationError("toolName must be a string.", field="toolName")
        trimmed_tool = raw_tool.strip()
        if not trimmed_tool or len(trimmed_tool) > ISSUE_LIMITS["toolNameMax"]:
            raise IssueReportValidationError(
                f"toolName must be 1-{ISSUE_LIMITS['toolNameMax']} characters when provided.",
                field="toolName",
            )
        if _SINGLE_LINE_CONTROL_RE.search(trimmed_tool):
            raise IssueReportValidationError(
                "toolName must be a single line without control characters.",
                field="toolName",
            )
        tool_name = trimmed_tool

    version: str = __version__
    if "version" in raw and raw["version"] is not None:
        raw_ver = raw["version"]
        if not isinstance(raw_ver, str):
            raise IssueReportValidationError("version must be a string.", field="version")
        trimmed_ver = raw_ver.strip()
        if not trimmed_ver or len(trimmed_ver) > ISSUE_LIMITS["versionMax"]:
            raise IssueReportValidationError(
                f"version must be 1-{ISSUE_LIMITS['versionMax']} characters when provided.",
                field="version",
            )
        if _SINGLE_LINE_CONTROL_RE.search(trimmed_ver):
            raise IssueReportValidationError(
                "version must be a single line without control characters.",
                field="version",
            )
        version = trimmed_ver

    redacted_diagnostics: str | None = None
    if "redactedDiagnostics" in raw and raw["redactedDiagnostics"] is not None:
        raw_diag = raw["redactedDiagnostics"]
        if not isinstance(raw_diag, str):
            raise IssueReportValidationError(
                "redactedDiagnostics must be a string.",
                field="redactedDiagnostics",
            )
        trimmed_diag = raw_diag.strip()
        if not trimmed_diag or len(trimmed_diag) > ISSUE_LIMITS["redactedDiagnosticsMax"]:
            raise IssueReportValidationError(
                f"redactedDiagnostics must be 1-{ISSUE_LIMITS['redactedDiagnosticsMax']} characters when provided.",
                field="redactedDiagnostics",
            )
        if _MULTILINE_CONTROL_RE.search(trimmed_diag):
            raise IssueReportValidationError(
                "redactedDiagnostics contains invalid control characters.",
                field="redactedDiagnostics",
            )
        redacted_diagnostics = trimmed_diag

    confirmed_by_user = False
    if "confirmedByUser" in raw:
        raw_confirmed = raw["confirmedByUser"]
        if not isinstance(raw_confirmed, bool):
            raise IssueReportValidationError(
                "confirmedByUser must be a boolean.",
                field="confirmedByUser",
            )
        confirmed_by_user = raw_confirmed

    # Single boundary sanitizer: fail fast on any secret, PII, or raw home path.
    _assert_clean_field("title", title)
    _assert_clean_field("description", description)
    if tool_name is not None:
        _assert_clean_field("toolName", tool_name)
    _assert_clean_field("version", version)
    if redacted_diagnostics is not None:
        _assert_clean_field("redactedDiagnostics", redacted_diagnostics)

    return ValidatedIssueReport(
        category=category,
        title=title,
        description=description,
        version=version,
        confirmed_by_user=confirmed_by_user,
        tool_name=tool_name,
        redacted_diagnostics=redacted_diagnostics,
    )


def format_issue_markdown(
    report: ValidatedIssueReport,
    *,
    diagnostics: str,
) -> str:
    """Render a clean, sanitized GitHub issue body in Markdown."""
    meta = [
        f"**Category:** `{report.category}`",
        f"**FMU Version:** `{report.version}`",
    ]
    if report.tool_name:
        meta.append(f"**Tool:** `{report.tool_name}`")

    sections = [
        "\n".join(meta),
        f"### Description\n\n{report.description}",
        f"### Redacted Diagnostics\n\n```text\n{diagnostics}\n```",
    ]
    return "\n\n".join(sections)


def _encode_github_issue_url(title: str, body: str, labels: Sequence[str]) -> str:
    query = urlencode(
        {
            "title": title,
            "body": body,
            "labels": ",".join(labels),
        },
        quote_via=quote,
    )
    return f"{GITHUB_ISSUES_NEW_URL}?{query}"


def build_github_issue_url(
    title: str,
    body: str,
    labels: Sequence[str],
    *,
    max_url_chars: int = MAX_GITHUB_ISSUE_URL_CHARS,
) -> tuple[str, bool]:
    """Build a prefilled GitHub new-issue URL capped at max_url_chars with truncation flag."""
    full_url = _encode_github_issue_url(title, body, labels)
    if len(full_url) <= max_url_chars:
        return full_url, False

    note_only = _encode_github_issue_url(title, _URL_TRUNCATION_NOTE.lstrip(), labels)
    if len(note_only) > max_url_chars:
        return _encode_github_issue_url(title, "", labels), True

    lo = 0
    hi = len(body)
    best_url = note_only
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate_body = body[:mid].rstrip() + _URL_TRUNCATION_NOTE
        candidate_url = _encode_github_issue_url(title, candidate_body, labels)
        if len(candidate_url) <= max_url_chars:
            best_url = candidate_url
            lo = mid + 1
        else:
            hi = mid - 1
    return best_url, True


SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]


def check_gh_auth(
    *,
    which_fn: Callable[[str], str | None] | None = None,
    run_fn: SubprocessRunner | None = None,
) -> tuple[bool, str | None]:
    """Return (is_authenticated, gh_binary_path) without modifying any state."""
    which = which_fn or shutil.which
    run = run_fn or subprocess.run
    gh_bin = which("gh")
    if not gh_bin:
        return False, None
    try:
        proc = run(
            [gh_bin, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, gh_bin
    return proc.returncode == 0, gh_bin


def _submit_via_gh(
    gh_bin: str,
    *,
    title: str,
    body: str,
    labels: Sequence[str],
    run_fn: SubprocessRunner | None = None,
) -> tuple[bool, str | None, int | None, str | None]:
    """Submit a confirmed issue via local authenticated `gh issue create`."""
    run = run_fn or subprocess.run
    cmd = [
        gh_bin,
        "issue",
        "create",
        "--repo",
        GITHUB_REPO,
        "--title",
        title,
        "--body",
        body,
    ]
    for label in labels:
        cmd.extend(["--label", label])

    try:
        proc = run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, None, None, str(exc)

    if proc.returncode != 0:
        err_text = (proc.stderr or proc.stdout or "").strip()
        if "label" in err_text.lower() and ("not found" in err_text.lower() or "could not add" in err_text.lower()):
            fallback_cmd = [
                gh_bin,
                "issue",
                "create",
                "--repo",
                GITHUB_REPO,
                "--title",
                title,
                "--body",
                body,
            ]
            try:
                proc = run(fallback_cmd, capture_output=True, text=True, timeout=30, check=False)
            except (OSError, subprocess.SubprocessError) as exc:
                return False, None, None, str(exc)

    if proc.returncode != 0:
        err_text = (proc.stderr or proc.stdout or f"gh exited with code {proc.returncode}").strip()
        return False, None, None, err_text

    issue_url = next(
        (line.strip() for line in (proc.stdout or "").splitlines() if line.strip().startswith("http")),
        (proc.stdout or "").strip(),
    )
    num_match = _ISSUE_URL_NUMBER_RE.search(issue_url)
    issue_number = int(num_match.group(1)) if num_match else None
    return True, issue_url or None, issue_number, None


def handle_report_issue(
    raw: Any,
    *,
    diagnostics_collector: Callable[[], str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    run_fn: SubprocessRunner | None = None,
) -> dict[str, Any]:
    """Execute Option A two-step issue reporting (draft_ready -> confirmed gh submit or URL fallback)."""
    validated = parse_issue_report_input(raw)
    collector = diagnostics_collector or collect_redacted_diagnostics
    diagnostics = (
        validated.redacted_diagnostics
        if validated.redacted_diagnostics is not None
        else collector()
    )
    labels = [AGENT_REPORT_LABEL, validated.category]
    markdown_body = format_issue_markdown(validated, diagnostics=diagnostics)
    github_issue_url, url_truncated = build_github_issue_url(
        validated.title,
        markdown_body,
        labels,
    )
    can_submit_via_gh, gh_bin = check_gh_auth(which_fn=which_fn, run_fn=run_fn)

    draft: dict[str, Any] = {
        "repository": GITHUB_REPO,
        "category": validated.category,
        "labels": labels,
        "title": validated.title,
        "body": markdown_body,
        "version": validated.version,
        "redactedDiagnostics": diagnostics,
    }
    if validated.tool_name is not None:
        draft["toolName"] = validated.tool_name

    if not validated.confirmed_by_user:
        out: dict[str, Any] = {
            "ok": True,
            "status": "draft_ready",
            "confirmedByUser": False,
            "draft": draft,
            "githubIssueUrl": github_issue_url,
            "urlTruncated": url_truncated,
            "canSubmitViaGh": can_submit_via_gh,
            "nextStep": (
                "Show this sanitized draft to the user for confirmation. "
                "Once confirmed, re-run report_issue with confirmedByUser=true to submit via gh CLI, "
                "or open githubIssueUrl in a browser."
            ),
        }
        if url_truncated:
            out["markdownFallback"] = markdown_body
        return out

    if can_submit_via_gh and gh_bin:
        submitted, issue_url, issue_number, gh_err = _submit_via_gh(
            gh_bin,
            title=validated.title,
            body=markdown_body,
            labels=labels,
            run_fn=run_fn,
        )
        if submitted and issue_url:
            return {
                "ok": True,
                "status": "submitted",
                "confirmedByUser": True,
                "issueUrl": issue_url,
                "issueNumber": issue_number,
                "draft": draft,
                "githubIssueUrl": github_issue_url,
                "canSubmitViaGh": True,
            }
        fallback: dict[str, Any] = {
            "ok": True,
            "status": "manual_submission_required",
            "confirmedByUser": True,
            "draft": draft,
            "githubIssueUrl": github_issue_url,
            "urlTruncated": url_truncated,
            "canSubmitViaGh": False,
            "ghError": gh_err or "gh issue create failed",
            "message": (
                "gh issue create did not complete; open githubIssueUrl in a browser "
                "to submit the sanitized issue."
            ),
        }
        if url_truncated:
            fallback["markdownFallback"] = markdown_body
        return fallback

    unauth: dict[str, Any] = {
        "ok": True,
        "status": "manual_submission_required",
        "confirmedByUser": True,
        "draft": draft,
        "githubIssueUrl": github_issue_url,
        "urlTruncated": url_truncated,
        "canSubmitViaGh": False,
        "message": (
            "GitHub CLI (gh) is not installed or not authenticated. "
            "Open githubIssueUrl in a browser to submit the issue (or run `gh auth login`)."
        ),
    }
    if url_truncated:
        unauth["markdownFallback"] = markdown_body
    return unauth
