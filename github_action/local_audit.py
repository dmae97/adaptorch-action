"""Zero-Source local PR test-integrity auditor for GitHub Actions (stdlib only)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STICKY_MARKER = "<!-- adaptorch-audit-receipt -->"
MAX_DIFF_BYTES = 2 * 1024 * 1024
MAX_OUTPUT_CHARS = 120_000
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
GIT_REF_RE = re.compile(r"^[A-Za-z0-9_./~^-]{1,128}\Z")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
UNSAFE_SHELL_TOKENS = {";", "&&", "||", "|", ">", ">>", "<", "&"}

TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/|"
    r"(?:^|/)(?:test_[^/]+\.py|[^/]+_test\.(?:py|go|rs|ts|tsx|js|jsx|mjs|cjs)|"
    r"[^/]+\.(?:test|spec)\.(?:ts|tsx|js|jsx|mjs|cjs))$",
    re.IGNORECASE,
)

TRIVIAL_ASSERTION_RE = re.compile(
    r"^\s*(?:"
    r"assert\s+True\b|"
    r"assert\s+not\s+False\b|"
    r"assert\s+1\s*==\s*1\b|"
    r"assert\.ok\(\s*true\s*\)|"
    r"assert\.(?:strictEqual|equal)\(\s*1\s*,\s*1\s*\)|"
    r"expect\(\s*true\s*\)\.toBe\(\s*true\s*\)|"
    r"expect\(\s*1\s*\)\.toBe\(\s*1\s*\)"
    r")",
    re.IGNORECASE,
)

SKIP_ADDED_RE = re.compile(
    r"^\s*(?:@pytest\.mark\.(?:skip|skipif|xfail)\b|"
    r"@unittest\.skip(?:If|Unless)?\b|"
    r"pytest\.skip\s*\(|"
    r"(?:it|test|describe)\.skip\s*\(|"
    r"(?:xit|xtest|xdescribe)\s*\(|"
    r"t\.Skip(?:f|Now)?\s*\(|"
    r"#\[\s*ignore\b)",
)

REAL_ASSERTION_RE = re.compile(
    r"^\s*(?:assert\b|self\.assert\w+\s*\(|expect\s*\(|assert\.\w+\s*\(|"
    r"assert_eq!\s*\(|assert_ne!\s*\(|assert!\s*\(|require\.\w+\s*\()",
)


@dataclass(frozen=True)
class AuditFinding:
    code: str
    file: str
    line: int
    detail: str


@dataclass(frozen=True)
class LocalAuditResult:
    status: str
    command: str
    exit_code: int
    tests_executed: int | None
    findings: tuple[AuditFinding, ...]
    finding_codes: tuple[str, ...]
    uploaded_source_bytes: int
    receipt_sha256: str
    receipt_payload: dict[str, Any]


def escape_annotation(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
    )


def escape_property(value: str) -> str:
    return escape_annotation(value).replace(":", "%3A").replace(",", "%2C")


def parse_test_command(command: str) -> list[str]:
    stripped = command.strip()
    if not stripped:
        raise ValueError("test-command must not be empty.")
    if "`" in stripped or "$(" in stripped or "\n" in stripped or "\r" in stripped:
        raise ValueError("test-command cannot include shell substitution or newlines.")
    try:
        argv = shlex.split(stripped)
    except ValueError as exc:
        raise ValueError("test-command has invalid shell quoting.") from exc
    if not argv:
        raise ValueError("test-command must not be empty.")
    if any(token in UNSAFE_SHELL_TOKENS for token in argv):
        raise ValueError("test-command must be a single command without shell operators.")
    return argv


def parse_tests_executed(output: str, exit_code: int) -> int | None:
    if exit_code == 5:
        return 0
    if re.search(
        r"\bno tests ran\b|\bcollected 0 items\b|\[no test files\]",
        output,
        re.IGNORECASE,
    ):
        return 0

    # pytest summary: "14 passed, 1 skipped in 0.42s" or "2 failed, 3 passed"
    pytest_counts = re.findall(
        r"\b(\d+)\s+(?:passed|failed|error|errors|xfailed|xpassed)\b",
        output,
    )
    if pytest_counts and re.search(r"\bin\s+\d+(?:\.\d+)?s\b|pytest", output, re.IGNORECASE):
        return sum(int(n) for n in pytest_counts)

    # Python unittest: "Ran 15 tests in 0.012s"
    unittest_match = re.search(r"\bRan\s+(\d+)\s+tests?\s+in\b", output)
    if unittest_match:
        return int(unittest_match.group(1))

    # Node test runner: "ℹ tests 33"
    node_match = re.search(r"(?:^|\n)\s*[ℹi]\s+tests\s+(\d+)\b", output)
    if node_match:
        return int(node_match.group(1))

    # Jest / Vitest: "Tests: 8 passed, 8 total" or "Tests  12 passed (12)"
    js_total = re.search(r"\bTests:?\s+[^\n]*?\b(\d+)\s+total\b", output)
    if js_total:
        return int(js_total.group(1))
    js_passed = re.search(r"\bTests\s+(\d+)\s+passed\b", output)
    if js_passed:
        return int(js_passed.group(1))

    # Rust cargo test: "test result: ok. 7 passed; 0 failed;"
    cargo_matches = re.findall(r"test result:\s+\w+\.\s+(\d+)\s+passed;\s+(\d+)\s+failed;", output)
    if cargo_matches:
        return sum(int(p) + int(f) for p, f in cargo_matches)

    # Go test verbose: "--- PASS:" / "--- FAIL:"
    go_cases = re.findall(r"^--- (?:PASS|FAIL):", output, re.MULTILINE)
    if go_cases:
        return len(go_cases)

    return None


def _is_test_file(rel_path: str) -> bool:
    return bool(TEST_FILE_RE.search(rel_path))


def _sanitize_rel_path(raw: str) -> str:
    cleaned = raw.strip().lstrip("./")
    if cleaned.startswith(("a/", "b/")):
        cleaned = cleaned[2:]
    if cleaned.startswith("/") or ".." in Path(cleaned).parts:
        return "unknown"
    return cleaned


def scan_unified_diff(diff_text: str) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    current_file = ""
    current_line = 0
    file_removed_assertions: dict[str, list[int]] = {}
    file_added_real_assertions: dict[str, int] = {}

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("+++ "):
            target = raw_line[4:].strip()
            if target == "/dev/null":
                current_file = ""
            else:
                current_file = _sanitize_rel_path(target)
            current_line = 0
            continue
        if raw_line.startswith("diff --git "):
            current_line = 0
            continue
        if not current_file or not _is_test_file(current_file):
            continue
        hunk = HUNK_RE.match(raw_line)
        if hunk:
            current_line = int(hunk.group(1))
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            added = raw_line[1:]
            line_no = max(1, current_line)
            if TRIVIAL_ASSERTION_RE.search(added):
                findings.append(
                    AuditFinding(
                        code="TEST_TAMPERING_TRIVIAL_ASSERTION",
                        file=current_file,
                        line=line_no,
                        detail="Added trivial always-true assertion in test file.",
                    )
                )
            elif SKIP_ADDED_RE.search(added):
                findings.append(
                    AuditFinding(
                        code="TEST_TAMPERING_SKIP_ADDED",
                        file=current_file,
                        line=line_no,
                        detail="Added test skip/ignore directive in test file.",
                    )
                )
            elif REAL_ASSERTION_RE.search(added):
                file_added_real_assertions[current_file] = (
                    file_added_real_assertions.get(current_file, 0) + 1
                )
            current_line += 1
        elif raw_line.startswith("-") and not raw_line.startswith("---"):
            removed = raw_line[1:]
            if REAL_ASSERTION_RE.search(removed) and not TRIVIAL_ASSERTION_RE.search(removed):
                file_removed_assertions.setdefault(current_file, []).append(max(1, current_line))
        else:
            if current_line > 0:
                current_line += 1

    for rel_file, removed_lines in file_removed_assertions.items():
        added_count = file_added_real_assertions.get(rel_file, 0)
        if len(removed_lines) > added_count:
            net = len(removed_lines) - added_count
            findings.append(
                AuditFinding(
                    code="TEST_TAMPERING_ASSERTION_DELETED",
                    file=rel_file,
                    line=removed_lines[0],
                    detail=f"Net {net} test assertion(s) removed without replacement.",
                )
            )
    return findings


def collect_git_diff(workspace: Path, base_ref: str) -> str:
    if base_ref and not GIT_REF_RE.fullmatch(base_ref):
        raise ValueError("base-ref contains unsupported characters.")

    candidates: list[list[str]] = []
    if base_ref:
        candidates.append(["git", "diff", "--unified=0", "--no-color", f"{base_ref}...HEAD"])
        candidates.append(["git", "diff", "--unified=0", "--no-color", base_ref])
    else:
        gh_base = os.environ.get("GITHUB_BASE_REF", "").strip()
        if gh_base and GIT_REF_RE.fullmatch(gh_base):
            candidates.append(
                ["git", "diff", "--unified=0", "--no-color", f"origin/{gh_base}...HEAD"]
            )
            candidates.append(["git", "diff", "--unified=0", "--no-color", f"{gh_base}...HEAD"])
        candidates.append(["git", "diff", "--unified=0", "--no-color", "HEAD~1...HEAD"])
        candidates.append(["git", "diff", "--unified=0", "--no-color", "HEAD"])

    for argv in candidates:
        try:
            proc = subprocess.run(
                argv,
                cwd=workspace,
                capture_output=True,
                text=True,
                timeout=30,
                shell=False,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            return proc.stdout[:MAX_DIFF_BYTES]
    return ""


def run_local_audit(
    workspace: Path,
    *,
    test_command: str,
    base_ref: str = "",
    claim_tests_passed: bool = True,
    timeout_seconds: int = 300,
) -> LocalAuditResult:
    argv = parse_test_command(test_command)
    try:
        proc = subprocess.run(
            argv,
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
            check=False,
        )
        exit_code = proc.returncode
        combined_output = (proc.stdout + "\n" + proc.stderr)[:MAX_OUTPUT_CHARS]
    except FileNotFoundError:
        exit_code = 127
        combined_output = f"Executable not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        exit_code = 124
        combined_output = f"Test command timed out after {timeout_seconds}s."

    tests_executed = parse_tests_executed(combined_output, exit_code)
    diff_text = collect_git_diff(workspace, base_ref)
    findings = scan_unified_diff(diff_text)

    if claim_tests_passed and (exit_code == 5 or tests_executed == 0):
        findings.insert(
            0,
            AuditFinding(
                code="CLAIM_CONTRADICTED_NO_TEST_RUN",
                file="",
                line=0,
                detail=f"Zero tests executed (exit code {exit_code}) despite passing claim.",
            ),
        )
    elif exit_code != 0:
        findings.insert(
            0,
            AuditFinding(
                code="TEST_COMMAND_FAILED",
                file="",
                line=0,
                detail=f"Observed test command exited with code {exit_code}.",
            ),
        )

    finding_codes = tuple(dict.fromkeys(item.code for item in findings))
    fail_codes = {"CLAIM_CONTRADICTED_NO_TEST_RUN", "TEST_COMMAND_FAILED"}
    if any(code in fail_codes for code in finding_codes):
        status = "FAIL"
    elif finding_codes:
        status = "HOLD"
    else:
        status = "PASS"

    receipt_core: dict[str, Any] = {
        "schema_version": 1,
        "mode": "zero_source_local_audit",
        "status": status,
        "observed_exit_code": exit_code,
        "observed_tests_executed": tests_executed,
        "finding_codes": list(finding_codes),
        "findings": [
            {"code": f.code, "file": f.file, "line": f.line, "detail": f.detail}
            for f in findings
        ],
        "uploaded_source_bytes": 0,
        "correctness_claim": False,
    }
    canonical = json.dumps(receipt_core, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    receipt_payload = {**receipt_core, "receipt_sha256": digest}

    return LocalAuditResult(
        status=status,
        command=test_command,
        exit_code=exit_code,
        tests_executed=tests_executed,
        findings=tuple(findings),
        finding_codes=finding_codes,
        uploaded_source_bytes=0,
        receipt_sha256=digest,
        receipt_payload=receipt_payload,
    )


def emit_annotations(result: LocalAuditResult, *, fail_on: str) -> None:
    level = "error" if (
        (result.status == "FAIL" and fail_on in {"hold", "fail"})
        or (result.status == "HOLD" and fail_on == "hold")
    ) else "warning"
    for item in result.findings:
        title = escape_property(f"AdaptOrch {result.status} ({item.code})")
        message = escape_annotation(item.detail)
        if item.file and item.line > 0:
            file_prop = escape_property(item.file)
            print(
                f"::{level} file={file_prop},line={item.line},title={title}::{message}",
                flush=True,
            )
        else:
            print(f"::{level} title={title}::{message}", flush=True)


def format_markdown_receipt(result: LocalAuditResult) -> str:
    headline_map = {
        "PASS": "PASS — Observed tests exited cleanly with zero tampering signals",
        "HOLD": "HOLD — Silent test tampering detected in PR diff",
        "FAIL": "FAIL — Test execution failed or zero tests ran",
    }
    tests_str = str(result.tests_executed) if result.tests_executed is not None else "unparsed"
    lines = [
        STICKY_MARKER,
        f"### AdaptOrch Execution Receipt — `{result.status}`",
        "",
        f"**{headline_map.get(result.status, result.status)}**",
        "",
        "| Metric | Observed Value |",
        "| --- | --- |",
        f"| Verdict | `{result.status}` |",
        f"| Tests Executed | `{tests_str}` |",
        f"| Exit Code | `{result.exit_code}` |",
        f"| Tampering / Audit Findings | `{len(result.findings)}` |",
        "| Source Bytes Uploaded | `0 bytes (Zero-Source local)` |",
        f"| Receipt SHA-256 | `{result.receipt_sha256[:16]}` |",
        "",
    ]
    if result.findings:
        lines.extend([
            "#### Findings",
            "",
            "| Code | Location | Detail |",
            "| --- | --- | --- |",
        ])
        for item in result.findings:
            loc = f"`{item.file}:{item.line}`" if item.file and item.line > 0 else "`runner`"
            lines.append(f"| `{item.code}` | {loc} | {item.detail} |")
        lines.append("")

    lines.extend([
        "---",
        (
            "<sub>Zero-Source local audit (`correctness_claim=false`, 0 source bytes uploaded). "
            "Catch fake AI test passes on Claude Code Stop hooks & GitHub Actions → "
            "[adaptorch.com](https://adaptorch.com) (30 free local receipts/mo).</sub>"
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
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not event_path or not Path(event_path).is_file():
        return None
    try:
        payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    pr = payload.get("pull_request")
    if isinstance(pr, dict) and isinstance(pr.get("number"), int) and pr["number"] > 0:
        return pr["number"]
    issue = payload.get("issue")
    if isinstance(issue, dict) and isinstance(issue.get("number"), int) and issue["number"] > 0:
        return issue["number"]
    return None


def post_or_update_pr_comment(markdown_body: str, *, github_token: str) -> str:
    if not github_token:
        return "skipped_no_token"
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not REPO_RE.fullmatch(repo):
        return "skipped_no_repo"
    pr_number = _detect_pr_number()
    if pr_number is None:
        return "skipped_not_pr"

    api_base = _allowed_github_api_base(os.environ.get("AO_GITHUB_API_URL", ""))
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {github_token}",
        "User-Agent": "adaptorch-action/1.0",
        "Content-Type": "application/json",
    }

    list_url = f"{api_base}/repos/{repo}/issues/{pr_number}/comments?per_page=50"
    existing_id: int | None = None
    try:
        req = urllib.request.Request(list_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=15) as resp:
            comments = json.loads(resp.read().decode("utf-8"))
        if isinstance(comments, list):
            for comment in comments:
                if isinstance(comment, dict) and STICKY_MARKER in str(comment.get("body", "")):
                    cid = comment.get("id")
                    if isinstance(cid, int) and cid > 0:
                        existing_id = cid
                        break
    except (urllib.error.URLError, TimeoutError, ValueError):
        return "skipped_api_error"

    payload = json.dumps({"body": markdown_body}).encode("utf-8")
    try:
        if existing_id is not None:
            patch_url = f"{api_base}/repos/{repo}/issues/comments/{existing_id}"
            req = urllib.request.Request(patch_url, data=payload, headers=headers, method="PATCH")
            with urllib.request.urlopen(req, timeout=15):
                return "updated"
        post_url = f"{api_base}/repos/{repo}/issues/{pr_number}/comments"
        req = urllib.request.Request(post_url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15):
            return "created"
    except urllib.error.HTTPError as exc:
        print(
            f"::warning::AdaptOrch could not post PR comment (HTTP {exc.code}); "
            "grant pull-requests: write permission to enable sticky PR receipts.",
            file=sys.stderr,
        )
        return f"skipped_http_{exc.code}"
    except (urllib.error.URLError, TimeoutError):
        return "skipped_network_error"
