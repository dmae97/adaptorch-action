"""Sticky GitHub pull-request comment formatter and updater (stdlib only).

Renders only server-reported AdaptOrch run metadata and coarse verification status.
Contains zero evaluation, scoring, or verdict logic.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

STICKY_MARKER = "<!-- adaptorch-action-report -->"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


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
