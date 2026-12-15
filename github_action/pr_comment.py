"""Sticky GitHub pull-request comment formatter and updater (stdlib only).

Supports both:
- Zero-API-Key PR Diff Guard & Size Summary mode (generic diff stats + secret alerts).
- Remote AdaptOrch Evidence mode (server-reported run metadata and verification status).
Contains zero proprietary scoring, tampering heuristics, or verdict algorithms.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from audit_bridge import AuditResult
from git_diff import CheckOutcome, GitDiffBundle
from pesco_lite import PescoLiteAdvice

STICKY_MARKER = "<!-- adaptorch-action-report -->"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


def escape_annotation_prop(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def format_pr_guard_markdown(
    bundle: GitDiffBundle,
    *,
    check_outcome: CheckOutcome | None = None,
    blocked: bool = False,
    pesco_advice: PescoLiteAdvice | None = None,
    audit: AuditResult | None = None,
) -> str:
    """Render a local guard comment and any optional audit result."""
    badge = "ALERT" if blocked else "OK"
    if audit is not None and not blocked and (audit.status != "PASS" or audit.upload == "error"):
        badge = "REVIEW"
    if audit is not None:
        heading = f"### AdaptOrch PESCO-LITE · PR Diff Guard (`{badge}` · Audit `{audit.status}`)"
    elif pesco_advice is not None:
        heading = (
            f"### AdaptOrch PESCO-LITE · PR Diff Guard "
            f"(`{badge}` · `{pesco_advice.topology}` · Risk `{pesco_advice.risk}`)"
        )
    else:
        heading = f"### AdaptOrch PR Diff Guard (`{badge}` · Size `{bundle.size_label}`)"

    lines = [
        STICKY_MARKER,
        heading,
        "",
        "| Metric | Value |",
        "| --- | --- |",
    ]
    if pesco_advice is not None:
        mode = "zero API key, 100% local runner"
        if audit is not None:
            mode = "local checks, " + ("upload disabled" if audit.upload == "disabled" else "upload requested")
        lines.extend([
            f"| Mode | `{pesco_advice.mode}` ({mode}) |",
            f"| Review Topology | `{pesco_advice.topology}` |",
            f"| Structural Risk | `{pesco_advice.risk}` |" if audit is not None
            else f"| Risk Tier | `{pesco_advice.risk}` |",
        ])
    lines.extend([
        f"| PR Size | `{bundle.size_label}` (`+{bundle.additions}` / `-{bundle.deletions}`) |",
        f"| Files Changed | `{bundle.changed_files}` (`{bundle.source_files}` source, `{bundle.test_files}` test) |",
        f"| Secret / Sensitive Alerts | `{len(bundle.secret_alerts)}` |",
        f"| Base Ref -> Head | `{bundle.base_ref}` -> `{bundle.head_sha[:12]}` |",
        f"| Diff SHA-256 | `{bundle.diff_sha256[:16]}` |",
    ])
    if check_outcome is not None:
        lines.append(
            f"| Check Command | exit `{check_outcome.exit_code}` "
            f"(`{check_outcome.duration_ms}ms`, sha `{check_outcome.stdout_sha256[:12]}`) |"
        )
    if pesco_advice is not None:
        if audit is None or audit.status == "PASS" or pesco_advice.risk == "BLOCKED":
            lines.extend(["", f"> **PESCO-LITE Advice:** {pesco_advice.reason}"])
        lines.extend([
            "",
            "#### PESCO-LITE Structural Checks" if audit is None else "#### PESCO-LITE Checks and Local Audit",
            "",
            "| Guard Check | Status | Detail |",
            "| --- | --- | --- |",
        ])
        for item in pesco_advice.checks:
            lines.append(f"| `{item.name}` | `{item.status}` | {item.detail} |")
    if audit is not None:
        lines.append(f"| `test-tampering` | `{audit.status}` | {audit.detail} |")
        lines.extend(["", "Audit results are review signals (`correctness_claim: false`)."])
        if audit.status == "HOLD":
            lines.append("Review changed assertions, skips and test evidence before accepting this change.")
        elif audit.status == "FAIL":
            lines.append("Check the test command and its exit status before relying on a pass claim.")
    if bundle.source_files > 0 and bundle.test_files == 0:
        lines.extend([
            "",
            "> **Note:** Source files changed with `0` test files updated in this diff.",
        ])
    if bundle.secret_alerts:
        lines.extend([
            "",
            "#### Secret / Sensitive-File Alerts",
            "",
            "| Rule | Location |",
            "| --- | --- |",
        ])
        for alert in bundle.secret_alerts:
            lines.append(f"| `{alert.rule}` | `{alert.file}:{alert.line}` |")
    if bundle.top_files:
        lines.extend([
            "",
            "<details>",
            f"<summary>Top changed files ({len(bundle.top_files)} shown)</summary>",
            "",
            "| File | +Added | -Deleted |",
            "| --- | ---: | ---: |",
        ])
        for item in bundle.top_files:
            lines.append(f"| `{item.path}` | `+{item.additions}` | `-{item.deletions}` |")
        lines.extend(["", "</details>"])
    if pesco_advice is not None and audit is None:
        footer = _pr_guard_bridge_footer(pesco_advice)
        if footer:
            lines.extend(["", "---", footer])
    return "\n".join([*lines, ""])


def _pr_guard_bridge_footer(advice: PescoLiteAdvice) -> str:
    """Invite a local audit only when a test-related check needs attention."""
    checks = {item.name: item.status for item in advice.checks}
    if checks.get("test-coverage-touch") == "WARN":
        campaign = "zero-test-edit"
        boundary = "This guard checks whether test files changed. It cannot tell if assertions were weakened."
    elif checks.get("local-check-command") == "FAIL":
        campaign = "check-failed"
        boundary = "This guard reports the command exit code. It cannot tell if assertions were weakened."
    else:
        return ""

    url = f"https://adaptorch.com/?utm_source=github-action&utm_medium=pr-comment&utm_campaign={campaign}"
    return (
        f"<sub>{boundary} [`adaptorch audit`]({url}) flags `assert True`, `it.skip` and deleted "
        "assertions locally (30 free receipts/mo, no card).</sub>"
    )


def format_report_markdown(values: dict[str, str]) -> str:
    """Render a clean Markdown report from server-reported outputs."""
    status = values.get("status", "UNKNOWN")
    verification = values.get("verification-status", "NOT_REQUESTED")
    lines = [
        STICKY_MARKER,
        f"### AdaptOrch Remote Evidence Report (`{status}`)",
        "",
        "| Field | Reported Value |",
        "| --- | --- |",
    ]
    rows = (
        ("run-id", "Run ID"),
        ("status", "Execution"),
        ("result-status", "Result"),
        ("evaluation-status", "Evaluation"),
        ("verification-status", "Verification"),
        ("diff-files", "Git Diff Files"),
        ("diff-bytes", "Git Diff Bytes"),
        ("diff-truncated", "Git Diff Truncated"),
    )
    for key, label in rows:
        value = values.get(key)
        if value:
            lines.append(f"| {label} | `{value}` |")
    diff_sha = values.get("diff-sha256")
    if diff_sha:
        lines.append(f"| Diff SHA-256 | `{diff_sha[:16]}` |")
    if verification == "PASSED":
        lines.extend(["", "Server reported verification status `PASSED` for recorded checks."])
    lines.extend([
        "",
        "---",
        (
            "<sub>Execution success is not a correctness verdict. "
            "Powered by [AdaptOrch](https://adaptorch.com) remote verification "
            "(all evaluation runs server-side).</sub>"
        ),
        "",
    ])
    return "\n".join(lines)


def _allowed_github_api_base(raw_url: str) -> str:
    cleaned = (raw_url or "https://api.github.com").rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme == "https" and parsed.hostname == "api.github.com":
        return "https://api.github.com"
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"} and parsed.port:
        return f"http://{parsed.hostname}:{parsed.port}"
    raise ValueError("GitHub API base URL must be https://api.github.com or loopback HTTP.")


def _detect_pr_number() -> int | None:
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not event_path:
        return None
    try:
        payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    pr = payload.get("pull_request")
    if isinstance(pr, dict) and isinstance(pr.get("number"), int):
        return int(pr["number"])
    issue = payload.get("issue")
    if isinstance(issue, dict) and isinstance(issue.get("number"), int) and "pull_request" in issue:
        return int(issue["number"])
    return None


def post_or_update_pr_comment(
    body: str,
    *,
    github_token: str,
    github_api_url: str = "https://api.github.com",
) -> str:
    """Create or update one sticky PR comment; returns created|updated|skipped."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    pr_number = _detect_pr_number()
    if not github_token or not pr_number or not REPO_RE.fullmatch(repo):
        return "skipped"

    base = _allowed_github_api_base(github_api_url)
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "adaptorch-action/1",
    }

    list_url = f"{base}/repos/{repo}/issues/{pr_number}/comments?per_page=100"
    existing_id: int | None = None
    try:
        req = urllib.request.Request(list_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=15) as resp:
            comments = json.loads(resp.read().decode("utf-8"))
        if isinstance(comments, list):
            for item in comments:
                if (
                    isinstance(item, dict)
                    and isinstance(item.get("id"), int)
                    and STICKY_MARKER in str(item.get("body", ""))
                ):
                    existing_id = int(item["id"])
                    break
    except (urllib.error.URLError, OSError, ValueError):
        return "skipped"

    payload = json.dumps({"body": body}).encode("utf-8")
    write_headers = {**headers, "Content-Type": "application/json"}
    try:
        if existing_id is not None:
            patch_url = f"{base}/repos/{repo}/issues/comments/{existing_id}"
            req = urllib.request.Request(
                patch_url, data=payload, headers=write_headers, method="PATCH"
            )
            with urllib.request.urlopen(req, timeout=15):
                return "updated"
        post_url = f"{base}/repos/{repo}/issues/{pr_number}/comments"
        req = urllib.request.Request(
            post_url, data=payload, headers=write_headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=15):
            return "created"
    except (urllib.error.URLError, OSError):
        return "skipped"
