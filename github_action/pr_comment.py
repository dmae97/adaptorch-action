"""Sticky GitHub pull-request comment formatter and updater (stdlib only).

Supports both:
- Zero-API-Key PR Diff Guard & Size Summary mode (generic diff stats + secret alerts).
- Remote AdaptOrch Evidence mode (server-reported run metadata and verification status).
Contains zero proprietary scoring, tampering heuristics, or verdict algorithms.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from pathlib import Path
from typing import IO

from git_diff import CheckOutcome, GitDiffBundle
from pesco_lite import PescoLiteAdvice

STICKY_MARKER = "<!-- adaptorch-action-report -->"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
_MAX_GH_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_COMMENT_PAGES = 10
_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog", "169.254.169.254"})


def escape_annotation_prop(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def escape_annotation_data(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def code_cell(value: str) -> str:
    """Safely format untrusted text inside a Markdown table inline-code cell."""
    cleaned = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in value)
    cleaned = (
        cleaned.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    max_run = 0
    cur = 0
    for ch in cleaned:
        if ch == "`":
            cur += 1
            if cur > max_run:
                max_run = cur
        else:
            cur = 0
    fence = "`" * (max_run + 1)
    if cleaned.startswith("`") or cleaned.endswith("`") or cleaned.startswith(" ") or cleaned.endswith(" "):
        return f"{fence} {cleaned} {fence}"
    return f"{fence}{cleaned}{fence}"


def _escape_md_text(value: str) -> str:
    cleaned = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in value)
    return cleaned.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def format_pr_guard_markdown(
    bundle: GitDiffBundle,
    *,
    check_outcome: CheckOutcome | None = None,
    blocked: bool = False,
    pesco_advice: PescoLiteAdvice | None = None,
    receipt_sha256: str = "",
    gate_markdown: str = "",
) -> str:
    """Render a concise local PESCO-LITE & PR diff guard comment (zero API key mode)."""
    has_warning = pesco_advice and any(item.status == "WARN" for item in pesco_advice.checks)
    badge = "ALERT" if blocked else ("REVIEW" if has_warning else "OK")
    if pesco_advice is not None:
        heading = (
            f"### AdaptOrch PESCO-LITE · PR Diff Guard "
            f"(`{badge}` · `{pesco_advice.topology}` · Risk `{pesco_advice.risk}`)"
        )
    else:
        heading = f"### AdaptOrch PR Diff Guard (`{badge}` · Size `{bundle.size_label}`)"

    secret_total = max(len(bundle.secret_alerts), bundle.total_secret_alerts)
    lines = [
        STICKY_MARKER,
        heading,
        "",
        *([gate_markdown] if gate_markdown else []),
        "| Metric | Value |",
        "| --- | --- |",
    ]
    if pesco_advice is not None:
        lines.extend([
            f"| Mode | `{pesco_advice.mode}` (structural checks on the runner, no AdaptOrch key) |",
            f"| Review Topology | `{pesco_advice.topology}` |",
            f"| Risk Tier | `{pesco_advice.risk}` |",
        ])
    file_breakdown = f"`{bundle.source_files}` source, `{bundle.test_files}` test"
    if bundle.docs_files:
        file_breakdown += f", `{bundle.docs_files}` docs"
    if bundle.ci_files:
        file_breakdown += f", `{bundle.ci_files}` CI"
    if bundle.binary_files:
        file_breakdown += f", `{bundle.binary_files}` binary"

    lines.extend([
        f"| PR Size | `{bundle.size_label}` (`+{bundle.additions}` / `-{bundle.deletions}`) |",
        f"| Files Changed | `{bundle.changed_files}` ({file_breakdown}) |",
        f"| Secret / Sensitive Alerts | `{secret_total}` |",
        f"| Base Ref -> Head | {code_cell(bundle.base_ref)} -> `{bundle.head_sha[:12]}` |",
        f"| Diff SHA-256 | `{bundle.diff_sha256[:16]}` |",
    ])
    if receipt_sha256:
        lines.append(f"| Zero-Source Receipt SHA-256 | `{receipt_sha256[:16]}` |")
    if check_outcome is not None:
        lines.append(
            f"| Check Command | exit `{check_outcome.exit_code}` "
            f"(`{check_outcome.duration_ms}ms`, sha `{check_outcome.stdout_sha256[:12]}`) |"
        )
    if pesco_advice is not None:
        lines.extend([
            "",
            f"> **PESCO-LITE Advice:** {_escape_md_text(pesco_advice.reason)}",
            "",
            "#### PESCO-LITE Structural Checks",
            "",
            "| Guard Check | Status | Detail |",
            "| --- | --- | --- |",
        ])
        for item in pesco_advice.checks:
            lines.append(
                f"| `{item.name}` | `{item.status}` | {_escape_md_text(item.detail)} |"
            )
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
            loc = f"{alert.file}:{alert.line}"
            lines.append(f"| `{alert.rule}` | {code_cell(loc)} |")
        if secret_total > len(bundle.secret_alerts):
            lines.append(
                f"\n> **Note:** Showing first `{len(bundle.secret_alerts)}` of `{secret_total}` secret alert(s)."
            )
    if bundle.ci_hazards:
        lines.extend([
            "",
            "#### CI Supply-Chain Hazards",
            "",
            "| Rule | Location |",
            "| --- | --- |",
        ])
        for hazard in bundle.ci_hazards:
            loc = f"{hazard.file}:{hazard.line}"
            lines.append(f"| `{hazard.rule}` | {code_cell(loc)} |")
        ci_hazards_total = max(len(bundle.ci_hazards), bundle.total_ci_hazards)
        if ci_hazards_total > len(bundle.ci_hazards):
            lines.append(
                f"\n> **Note:** Showing first `{len(bundle.ci_hazards)}` of `{ci_hazards_total}` CI hazard(s)."
            )
    if (
        pesco_advice is not None
        and pesco_advice.module_graph is not None
        and (pesco_advice.module_graph.edges or pesco_advice.module_graph.cycles)
    ):
        mg = pesco_advice.module_graph
        lines.extend([
            "",
            "#### Module Review Waves",
            "",
            f"Coupling density: `{mg.coupling_density:.2f}` · Edges: `{len(mg.edges)}` · Cycles: `{len(mg.cycles)}`",
            "",
        ])
        if mg.cycles:
            cycle_text = "; ".join(" <-> ".join(code_cell(m) for m in c) for c in mg.cycles)
            lines.append(f"- **Circular dependencies:** {cycle_text}")
        for idx, wave in enumerate(mg.waves, start=1):
            targets = ", ".join(code_cell(m) for m in wave)
            lines.append(f"- Wave `{idx}`: {targets}")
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
            lines.append(
                f"| {code_cell(item.path)} | `+{item.additions}` | `-{item.deletions}` |"
            )
        lines.extend(["", "</details>"])
    if pesco_advice is not None:
        footer = _pr_guard_bridge_footer(pesco_advice)
        if footer:
            lines.extend(["", "---", footer])
    return "\n".join([*lines, ""])


GUIDE_URL = (
    "https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action"
    "&utm_campaign=pr_checks"
)

# The URL carries a fixed help topic only. Never interpolate repository or run data.
_GUARD_HELP = (
    ("secret-hygiene", "secret",
     "Review the flagged location privately. Revoke any exposed credential and remove it from the change."),
    ("test-gate", "gate",
     "Open the tests named above. Confirm that each removal or new expectation is intended."),
    ("local-check-command", "check",
     "Reproduce the failed command in a trusted checkout and confirm its exit code before merging."),
    ("diff-integrity", "integrity",
     "Check the comparison range. Fetch full history or split a diff that exceeds the scan limit."),
    ("diff-scope", "size",
     "Split the change into smaller reviews and rerun the guard against each base."),
    ("ci-workflow-touch", "ci",
     "Review token permissions, triggers and pinned Action revisions before approving this workflow."),
    ("test-coverage-touch", "tests",
     "Review the affected behavior and run a focused regression test. A file count cannot tell if assertions were weakened."),
)


def _pr_guard_bridge_footer(advice: PescoLiteAdvice) -> str:
    """Offer one next step for the most urgent finding, leaving clean runs quiet."""
    checks = {item.name: item.status for item in advice.checks}
    for severity in ("FAIL", "WARN"):
        for name, topic, hint in _GUARD_HELP:
            if checks.get(name) == severity:
                return f"**Next step**  {hint} [GitHub review checklist]({GUIDE_URL}&utm_content={topic}#github-review)"
    return ""


def format_setup_failure() -> str:
    """No structural result was generated. Never report a remote run or echo user input."""
    return (
        "### AdaptOrch PR Guard · setup failed\n\n"
        "No report was produced. Check the step error, action inputs and checkout history. "
        "[Starter workflow](https://github.com/dmae97/adaptorch-action/blob/main/examples/adaptorch-pr-guard.yml) · "
        f"[GitHub review checklist]({GUIDE_URL}&utm_content=docs#github-review)\n"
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
            lines.append(f"| {label} | {code_cell(value)} |")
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


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _build_hardened_opener() -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=ctx),
    )


def _is_blocked_metadata_host(hostname: str) -> bool:
    lowered = hostname.rstrip(".").lower()
    if lowered in _METADATA_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        return False
    return ip.is_link_local or ip.is_unspecified or ip.is_multicast


def _allowed_github_api_base(raw_url: str) -> str:
    cleaned = (raw_url or "https://api.github.com").strip().rstrip("/")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) >= 127 or ch in {"\\", "?", "#"} for ch in cleaned):
        raise ValueError("GitHub API base URL contains unsafe characters.")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("GitHub API base URL must not include embedded credentials.")
    if parsed.query or parsed.fragment or not parsed.hostname:
        raise ValueError("GitHub API base URL is invalid.")
    if _is_blocked_metadata_host(parsed.hostname):
        raise ValueError("GitHub API base URL must not target link-local or metadata hosts.")
    if parsed.scheme == "https":
        path = parsed.path.rstrip("/")
        port_part = f":{parsed.port}" if parsed.port else ""
        return f"https://{parsed.hostname}{port_part}{path}"
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"} and parsed.port:
        return f"http://{parsed.hostname}:{parsed.port}"
    raise ValueError("GitHub API base URL must use HTTPS (api.github.com / GHES) or loopback HTTP.")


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


def _is_bot_comment(item: dict[str, object]) -> bool:
    user = item.get("user")
    if not isinstance(user, dict):
        return False
    user_type = str(user.get("type", "")).strip()
    login = str(user.get("login", "")).strip().lower()
    return user_type == "Bot" or login.endswith("[bot]")


def _next_page_url(link_header: str | None, base: str) -> str | None:
    if not link_header:
        return None
    match = _NEXT_LINK_RE.search(link_header)
    if not match:
        return None
    candidate = match.group(1).strip()
    if not candidate.startswith(base + "/"):
        return None
    return candidate


def _read_bounded_json(resp: IO[bytes]) -> object:
    data = resp.read(_MAX_GH_RESPONSE_BYTES + 1)
    if len(data) > _MAX_GH_RESPONSE_BYTES:
        raise ValueError("GitHub API response exceeded bounded size limit.")
    return json.loads(data.decode("utf-8"))


def post_or_update_pr_comment(
    body: str,
    *,
    github_token: str,
    github_api_url: str = "https://api.github.com",
) -> str:
    """Create or update one bot-owned sticky PR comment; returns created|updated|skipped."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    pr_number = _detect_pr_number()
    if not github_token or not pr_number or not REPO_RE.fullmatch(repo):
        return "skipped"

    base = _allowed_github_api_base(github_api_url)
    opener = _build_hardened_opener()
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "adaptorch-action/1",
    }

    next_url: str | None = f"{base}/repos/{repo}/issues/{pr_number}/comments?per_page=100"
    existing_id: int | None = None
    try:
        for _ in range(_MAX_COMMENT_PAGES):
            if not next_url:
                break
            req = urllib.request.Request(next_url, headers=headers, method="GET")
            with opener.open(req, timeout=15) as resp:
                comments = _read_bounded_json(resp)
                link_hdr = resp.headers.get("Link")
            if isinstance(comments, list):
                for item in comments:
                    if (
                        isinstance(item, dict)
                        and isinstance(item.get("id"), int)
                        and _is_bot_comment(item)
                        and STICKY_MARKER in str(item.get("body", ""))
                    ):
                        existing_id = int(item["id"])
                        break
            if existing_id is not None:
                break
            next_url = _next_page_url(link_hdr, base)
    except urllib.error.HTTPError as exc:
        print(
            f"::notice::AdaptOrch skipped PR comment lookup (HTTP {exc.code}; "
            "fork PRs or read-only tokens still receive job summaries and annotations).",
            flush=True,
        )
        return "skipped"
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
            with opener.open(req, timeout=15):
                return "updated"
        post_url = f"{base}/repos/{repo}/issues/{pr_number}/comments"
        req = urllib.request.Request(
            post_url, data=payload, headers=write_headers, method="POST"
        )
        with opener.open(req, timeout=15):
            return "created"
    except urllib.error.HTTPError as exc:
        print(
            f"::notice::AdaptOrch skipped PR comment write (HTTP {exc.code}; "
            "ensure pull-requests: write permission for non-fork PRs).",
            flush=True,
        )
        return "skipped"
    except (urllib.error.URLError, OSError):
        return "skipped"
