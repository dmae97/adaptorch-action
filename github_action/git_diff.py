"""Safe, opt-in git diff collection and secret redaction for the remote-only Action.

Contains only standard git plumbing and outbound secret/file filtering.
All analysis, verification, and verdicts execute exclusively on the remote AdaptOrch service.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DIFF_MAX_BYTES = 12_288
MIN_DIFF_MAX_BYTES = 1_024
MAX_DIFF_MAX_BYTES = 524_288
MAX_RAW_DIFF_BYTES = 4 * 1024 * 1024
DEFAULT_GIT_TIMEOUT_SECONDS = 30

GIT_REF_RE = re.compile(r"^[A-Za-z0-9_./~^][A-Za-z0-9_./~^-]{0,127}\Z")
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")

SENSITIVE_BASENAME_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*id_rsa*",
    "*id_ed25519*",
    "*credentials*",
    "*secret*",
    ".npmrc",
    ".pypirc",
    ".netrc",
)

LOCKFILE_BASENAMES: frozenset[str] = frozenset({
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "uv.lock",
    "Cargo.lock",
    "poetry.lock",
    "composer.lock",
    "Gemfile.lock",
    "go.sum",
})

REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    ),
    re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bado_(?:live|prod|test|mock)?_?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(\bAuthorization\s*:\s*Bearer\s+)[^\s\"']+"),
    re.compile(r"(?i)(\b(?:api[_-]?key|secret|token|password)\s*[=:]\s*[\"']?)[^\s\"']{12,}"),
)


@dataclass(frozen=True, slots=True)
class GitDiffBundle:
    """Bounded, redacted git diff ready to attach to a remote AdaptOrch run."""

    diff_text: str
    stat_text: str
    base_ref: str
    head_sha: str
    changed_files: int
    diff_bytes: int
    diff_sha256: str
    truncated: bool
    skipped_sensitive: int


def validate_git_ref(ref: str) -> str:
    cleaned = ref.strip()
    if not cleaned:
        return ""
    if (
        cleaned.startswith("-")
        or ".." in cleaned
        or "@{" in cleaned
        or not GIT_REF_RE.fullmatch(cleaned)
    ):
        raise ValueError("diff-base-ref contains unsupported or unsafe characters.")
    return cleaned


def parse_pathspecs(raw: str, *, field_name: str) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ()
    tokens = [part.strip() for part in re.split(r"[\n,]+", raw) if part.strip()]
    validated: list[str] = []
    for token in tokens:
        if (
            token.startswith(("-", "/", ":"))
            or "\x00" in token
            or ".." in Path(token).parts
        ):
            raise ValueError(f"{field_name} entries must be safe workspace-relative paths.")
        validated.append(token)
    return tuple(validated)


def _is_sensitive_or_lockfile(rel_path: str, extra_excludes: tuple[str, ...]) -> tuple[bool, bool]:
    """Return (should_exclude, is_sensitive)."""
    normalized = rel_path.strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    name = Path(normalized).name
    lower_name = name.lower()
    lower_path = normalized.lower()
    for pattern in SENSITIVE_BASENAME_GLOBS:
        if fnmatch.fnmatch(lower_name, pattern) or fnmatch.fnmatch(lower_path, pattern):
            return True, True
    if name in LOCKFILE_BASENAMES:
        return True, False
    for pattern in extra_excludes:
        if fnmatch.fnmatch(normalized, pattern) or fnmatch.fnmatch(name, pattern):
            return True, False
    return False, False


def _run_git(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=DEFAULT_GIT_TIMEOUT_SECONDS,
        shell=False,
        check=False,
    )


def _event_base_sha() -> str:
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not event_path:
        return ""
    try:
        payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    pr = payload.get("pull_request")
    if isinstance(pr, dict):
        base = pr.get("base")
        if isinstance(base, dict):
            sha = base.get("sha")
            if isinstance(sha, str) and HEX_SHA_RE.fullmatch(sha) and set(sha) != {"0"}:
                return sha
    before = payload.get("before")
    if isinstance(before, str) and HEX_SHA_RE.fullmatch(before) and set(before) != {"0"}:
        return before
    return ""


def _resolve_raw_diff(
    workspace: Path,
    *,
    base_ref: str,
    include_paths: tuple[str, ...],
) -> tuple[str, str]:
    """Return (resolved_base_label, raw_unified_diff)."""
    common_flags = ["--no-color", "--no-ext-diff", "--no-textconv", "--unified=3"]
    tail = ["--", *include_paths] if include_paths else ["--"]

    if base_ref:
        safe_ref = validate_git_ref(base_ref)
        for range_args in ([f"{safe_ref}...HEAD"], [safe_ref, "HEAD"]):
            proc = _run_git(workspace, ["diff", *common_flags, *range_args, *tail])
            if proc.returncode == 0:
                return safe_ref, proc.stdout[:MAX_RAW_DIFF_BYTES]
        raise ValueError(
            "Could not resolve diff-base-ref in git history; "
            "ensure actions/checkout uses fetch-depth: 0."
        )

    candidates: list[tuple[str, list[str]]] = []
    gh_base = os.environ.get("GITHUB_BASE_REF", "").strip()
    if gh_base:
        try:
            safe_gh_base = validate_git_ref(gh_base)
            candidates.append(
                (f"origin/{safe_gh_base}", ["diff", *common_flags, f"origin/{safe_gh_base}...HEAD", *tail])
            )
            candidates.append(
                (safe_gh_base, ["diff", *common_flags, f"{safe_gh_base}...HEAD", *tail])
            )
            candidates.append(
                (f"origin/{safe_gh_base}", ["diff", *common_flags, f"origin/{safe_gh_base}", "HEAD", *tail])
            )
        except ValueError:
            pass

    event_sha = _event_base_sha()
    if event_sha:
        candidates.append((event_sha[:12], ["diff", *common_flags, f"{event_sha}...HEAD", *tail]))
        candidates.append((event_sha[:12], ["diff", *common_flags, event_sha, "HEAD", *tail]))

    candidates.append(("HEAD~1", ["diff", *common_flags, "HEAD~1...HEAD", *tail]))
    candidates.append(("HEAD", ["show", "--format=", *common_flags, "HEAD", *tail]))
    candidates.append(("HEAD", ["diff", *common_flags, "HEAD", *tail]))

    for label, cmd in candidates:
        proc = _run_git(workspace, cmd)
        if proc.returncode == 0 and (proc.stdout.strip() or label == "HEAD"):
            return label, proc.stdout[:MAX_RAW_DIFF_BYTES]

    raise ValueError("Could not read git diff from workspace; check actions/checkout step.")


def _filter_diff_sections(
    raw_diff: str,
    extra_excludes: tuple[str, ...],
) -> tuple[str, list[str], int]:
    """Filter sensitive/excluded files out of a unified diff at file-header boundaries."""
    kept_chunks: list[str] = []
    kept_files: list[str] = []
    skipped_sensitive = 0

    current_lines: list[str] = []
    current_path = ""

    def flush() -> None:
        nonlocal skipped_sensitive
        if not current_lines:
            return
        exclude, sensitive = _is_sensitive_or_lockfile(current_path, extra_excludes)
        if exclude:
            if sensitive:
                skipped_sensitive += 1
            return
        kept_chunks.append("\n".join(current_lines))
        if current_path:
            kept_files.append(current_path)

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            flush()
            current_lines = [line]
            parts = line.split(" ")
            raw_b = parts[3] if len(parts) >= 4 else ""
            current_path = raw_b.removeprefix("b/")
            continue
        if current_lines:
            current_lines.append(line)
            if line.startswith("+++ ") and not current_path:
                target = line[4:].strip()
                if target != "/dev/null":
                    current_path = target.removeprefix("b/")

    flush()
    return "\n".join(kept_chunks), kept_files, skipped_sensitive


def redact_secrets(text: str, runtime_secrets: Iterable[str]) -> str:
    redacted = text
    for secret in runtime_secrets:
        if secret and len(secret) >= 6:
            redacted = redacted.replace(secret, "[REDACTED]")
    for pattern in REDACTION_PATTERNS:
        if pattern.groups:
            redacted = pattern.sub(r"\1[REDACTED]", redacted)
        else:
            redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    notice = f"\n... [diff truncated at {max_bytes} bytes]"
    budget = max(256, max_bytes - len(notice.encode("utf-8")))
    sliced = encoded[:budget].decode("utf-8", errors="ignore")
    last_nl = sliced.rfind("\n")
    if last_nl > 0:
        sliced = sliced[:last_nl]
    return sliced + notice, True


def collect_git_diff(
    workspace: Path,
    *,
    base_ref: str = "",
    include_paths: tuple[str, ...] = (),
    exclude_patterns: tuple[str, ...] = (),
    max_bytes: int = DEFAULT_DIFF_MAX_BYTES,
    runtime_secrets: Iterable[str] = (),
) -> GitDiffBundle:
    """Collect a bounded, redacted unified git diff from the workspace."""
    if not MIN_DIFF_MAX_BYTES <= max_bytes <= MAX_DIFF_MAX_BYTES:
        raise ValueError(
            f"diff-max-bytes must be between {MIN_DIFF_MAX_BYTES} and {MAX_DIFF_MAX_BYTES}."
        )
    rev_proc = _run_git(workspace, ["rev-parse", "HEAD"])
    head_sha = rev_proc.stdout.strip() if rev_proc.returncode == 0 else "unknown"

    resolved_base, raw_diff = _resolve_raw_diff(
        workspace,
        base_ref=base_ref,
        include_paths=include_paths,
    )
    filtered_diff, kept_files, skipped_sensitive = _filter_diff_sections(
        raw_diff,
        exclude_patterns,
    )
    sanitized = redact_secrets(filtered_diff, runtime_secrets)
    stat_lines = [f"- {path}" for path in kept_files[:50]]
    if len(kept_files) > 50:
        stat_lines.append(f"- ... ({len(kept_files) - 50} more file(s))")
    stat_text = "\n".join(stat_lines)

    bounded_diff, truncated = _truncate_utf8(sanitized, max_bytes)
    encoded = bounded_diff.encode("utf-8")
    return GitDiffBundle(
        diff_text=bounded_diff,
        stat_text=stat_text,
        base_ref=resolved_base,
        head_sha=head_sha,
        changed_files=len(kept_files),
        diff_bytes=len(encoded),
        diff_sha256=hashlib.sha256(encoded).hexdigest(),
        truncated=truncated,
        skipped_sensitive=skipped_sensitive,
    )


def format_diff_context(bundle: GitDiffBundle) -> str:
    """Format the sanitized diff bundle as a plain-text global_context block."""
    header = [
        "=== GIT DIFF METADATA ===",
        f"base_ref: {bundle.base_ref}",
        f"head_sha: {bundle.head_sha[:12]}",
        f"changed_files: {bundle.changed_files}",
        f"diff_bytes: {bundle.diff_bytes}",
        f"truncated: {str(bundle.truncated).lower()}",
    ]
    if bundle.skipped_sensitive > 0:
        header.append(f"sensitive_files_excluded: {bundle.skipped_sensitive}")
    if bundle.stat_text:
        header.extend(["", "=== CHANGED FILES ===", bundle.stat_text])
    if bundle.diff_text.strip():
        header.extend(["", "=== UNIFIED DIFF ===", bundle.diff_text])
    else:
        header.extend(["", "=== UNIFIED DIFF ===", "(no non-excluded diff changes)"])
    return "\n".join(header)
