"""Safe git diff collection, PR diff stats, secret scanning, and check execution (stdlib only).

Contains only standard git plumbing, open-source credential regex redaction,
and generic process execution. Zero proprietary AdaptOrch algorithms or scoring live here.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DIFF_MAX_BYTES = 12_288
MIN_DIFF_MAX_BYTES = 1_024
MAX_DIFF_MAX_BYTES = 524_288
MAX_RAW_DIFF_BYTES = 4 * 1024 * 1024
MAX_CHECK_OUTPUT_BYTES = 16 * 1024 * 1024
DEFAULT_GIT_TIMEOUT_SECONDS = 30
DEFAULT_CHECK_TIMEOUT_SECONDS = 300

GIT_SAFE_CONFIG_ARGS: tuple[str, ...] = (
    "-c",
    "core.quotepath=false",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "core.fsmonitor=false",
    "--no-pager",
)

GIT_REF_RE = re.compile(r"^[A-Za-z0-9_./~^][A-Za-z0-9_./~^-]{0,127}\Z")
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
UNSAFE_SHELL_TOKENS = {";", "&&", "||", "|", ">", ">>", "<", "&"}

STRIPPED_CHECK_ENV_EXACT = frozenset({
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "ACTIONS_RUNTIME_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    "ACTIONS_CACHE_SERVICE_V2",
})

GENERIC_TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?)/|"
    r"(?:^|/)test_[^/]+$|"
    r"(?:_test|\.(?:test|spec))\.[A-Za-z0-9]+$",
    re.IGNORECASE,
)

DOCS_META_BASENAMES: frozenset[str] = frozenset({
    "readme",
    "readme.md",
    "readme.rst",
    "readme.txt",
    "changelog",
    "changelog.md",
    "license",
    "license.md",
    "license.txt",
    "notice",
    "contributing.md",
    "security.md",
    "codeowners",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
})

DOCS_META_SUFFIXES: frozenset[str] = frozenset({
    ".md",
    ".mdx",
    ".rst",
    ".txt",
    ".adoc",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
})

CI_WORKFLOW_PATH_RE = re.compile(
    r"(?:^|/)\.github/workflows/[^/]+\.ya?ml$|"
    r"(?:^|/)action\.ya?ml$|"
    r"(?:^|/)\.gitlab-ci\.ya?ml$|"
    r"(?:^|/)\.circleci/config\.ya?ml$|"
    r"(?:^|/)Jenkinsfile$",
    re.IGNORECASE,
)

GENERATED_PATH_RE = re.compile(
    r"(?:\.min\.(?:js|css)|\.map|\.pb\.go|_pb2\.py|\.snap)$",
    re.IGNORECASE,
)

SAFE_ENV_TEMPLATE_NAMES: frozenset[str] = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
    ".env.schema",
    ".env.defaults",
})

SENSITIVE_BASENAME_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa",
    "id_rsa.*",
    "id_ed25519",
    "id_ed25519.*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "credentials.json",
    "service-account*.json",
    "*secrets*.yml",
    "*secrets*.yaml",
    "*secrets*.json",
    "*secrets*.toml",
    "*secrets*.ini",
    "*credentials*.yml",
    "*credentials*.yaml",
    "*credentials*.json",
    "*credentials*.toml",
    "*credentials*.ini",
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

_PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE " + r"KEY-----")
_PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE " + r"KEY-----")

CREDENTIAL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key-header", _PEM_BEGIN_RE),
    ("api-key-sk", re.compile(r"\bsk-(?:proj-|ant-|live-)?[A-Za-z0-9_-]{20,}\b")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("adaptorch-token", re.compile(r"\bado_(?:live|prod)_[A-Za-z0-9_-]{12,}\b")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b")),
    ("groq-api-key", re.compile(r"\bgsk_[0-9A-Za-z]{24,}\b")),
    ("hf-token", re.compile(r"\bhf_[0-9A-Za-z]{24,}\b")),
    ("npm-token", re.compile(r"\bnpm_[0-9A-Za-z]{24,}\b")),
    ("pypi-token", re.compile(r"\bpypi-[0-9A-Za-z_-]{24,}\b")),
    ("gitlab-token", re.compile(r"\bglpat-[0-9A-Za-z_-]{20,}\b")),
    ("stripe-webhook-secret", re.compile(r"\bwhsec_[0-9A-Za-z]{24,}\b")),
    ("supabase-token", re.compile(r"\bsbp_[0-9a-f]{40}\b")),
    ("digitalocean-token", re.compile(r"\bdop_v1_[0-9a-f]{64}\b")),
    ("xai-api-key", re.compile(r"\bxai-[0-9A-Za-z]{32,}\b")),
    ("sendgrid-api-key", re.compile(r"\bSG\.[0-9A-Za-z_-]{20,}\.[0-9A-Za-z_-]{30,}\b")),
    (
        "db-uri-password",
        re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:[^@\s]{8,}@"),
    ),
)

_SECRET_ASSIGNMENT_RE = re.compile(
    r"""(?i)(?:^|[\s,{(])(?:[A-Za-z0-9_.-]*(?:secret|token|api[_-]?key|apikey|passwd|password|"""
    r"""private[_-]?key|access[_-]?key|client[_-]?secret|auth[_-]?key|signing[_-]?key))"""
    r"""\s*[:=]\s*(?:["']([^"'\s]{20,128})["']|([^\s"';,)}\](]{20,128}))"""
)
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_SAFE_SECRET_SUBSTRINGS: tuple[str, ...] = (
    "placeholder",
    "example",
    "changeme",
    "your_",
    "your-",
    "xxxx",
    "0000",
    "123456",
    "${",
    "{{",
    "://",
)
_SAFE_SECRET_WORD_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:test|tests|testing|dummy|sample|example|fake|mock|"
    r"placeholder|changeme|redacted)(?:$|[^a-z0-9])"
)
_PATH_EXT_RE = re.compile(
    r"\.(?:py|js|jsx|ts|tsx|mjs|cjs|go|rs|java|rb|php|json|ya?ml|toml|ini|cfg|"
    r"conf|txt|md|rst|sh|bash|pem|key|crt|cer|p12|pfx|env|sql|xml|csv|html|css|svg|png|jpg)$"
)

_UNTRUSTED_EVENT_EXPR = (
    r"\$\{\{\s*github\.event\.(?:"
    r"issue\.(?:title|body)|"
    r"pull_request\.(?:title|body|head\.ref|head\.label)|"
    r"comment\.body|"
    r"review\.body|"
    r"review_comment\.body|"
    r"discussion\.(?:title|body)|"
    r"head_commit\.(?:message|author\.name|author\.email)|"
    r"commits\[[^\]]*\]\.message"
    r")\b"
)
_UNSAFE_SCRIPT_KEYS = frozenset({"run", "script", "command", "shell", "args"})
_ENV_KEY_BINDING_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*['\"]?\$\{\{")
_YAML_KEY_LINE_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(.*)$")
_BROAD_WRITE_PERM_RE = re.compile(
    r"^\s*(?:contents|id-token|actions|packages|security-events|statuses|pull-requests)\s*:\s*write\b"
)
_CHECKOUT_USES_RE = re.compile(r"^\s*uses\s*:\s*['\"]?actions/checkout@", re.IGNORECASE)
_CHECKOUT_HEAD_REF_RE = re.compile(
    r"^\s*ref\s*:\s*['\"]?\$\{\{\s*github\.event\.pull_request\.head\.(?:sha|ref)\s*\}\}"
)
CI_HAZARD_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "workflow-pull-request-target",
        re.compile(r"^\s*(?:on\s*:\s*(?:\[[^\]]*\b)?|-\s*)?pull_request_target\b"),
    ),
    ("workflow-write-all-permissions", re.compile(r"^\s*permissions\s*:\s*write-all\b")),
    (
        "workflow-unpinned-mutable-ref",
        re.compile(
            r"""^\s*(?:-\s*)?uses\s*:\s*["']?[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+"""
            r"""@(?:main|master|HEAD|latest|dev|develop)(?:["']|\s|#|$)"""
        ),
    ),
    ("workflow-script-injection", re.compile(_UNTRUSTED_EVENT_EXPR)),
)

REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:proj-|ant-|live-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bado_(?:live|prod|test|mock)?_?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b"),
    re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bgsk_[0-9A-Za-z]{24,}\b"),
    re.compile(r"\bhf_[0-9A-Za-z]{24,}\b"),
    re.compile(r"\bnpm_[0-9A-Za-z]{24,}\b"),
    re.compile(r"\bpypi-[0-9A-Za-z_-]{24,}\b"),
    re.compile(r"\bglpat-[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bwhsec_[0-9A-Za-z]{24,}\b"),
    re.compile(r"\bsbp_[0-9a-f]{40}\b"),
    re.compile(r"\bdop_v1_[0-9a-f]{64}\b"),
    re.compile(r"\bxai-[0-9A-Za-z]{32,}\b"),
    re.compile(r"\bSG\.[0-9A-Za-z_-]{20,}\.[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"(\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:)[^@\s]{8,}(@)"),
    re.compile(r"(?i)(\bAuthorization\s*:\s*Bearer\s+)[^\s\"']+"),
    re.compile(
        r"(?i)(\b[A-Za-z0-9_.-]*(?:api[_-]?key|apikey|secret|token|passwd|password|private[_-]?key|"
        r"access[_-]?key|client[_-]?secret|auth[_-]?key|signing[_-]?key)\s*[=:]\s*[\"']?)[^\s\"']{12,}"
    ),
)


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    length = len(text)
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _is_path_like_candidate(candidate: str, lowered: str) -> bool:
    if candidate.startswith(("/", "./", "../", "~/")):
        return True
    return candidate.count("/") >= 2 and bool(_PATH_EXT_RE.search(lowered))


def _detect_high_entropy_secret(added_text: str) -> bool:
    for match in _SECRET_ASSIGNMENT_RE.finditer(added_text):
        candidate = match.group(1) or match.group(2)
        if not candidate:
            continue
        lowered = candidate.lower()
        if any(token in lowered for token in _SAFE_SECRET_SUBSTRINGS):
            continue
        if _SAFE_SECRET_WORD_RE.search(lowered):
            continue
        if _is_path_like_candidate(candidate, lowered):
            continue
        if _UUID_RE.fullmatch(candidate) or _HEX_DIGEST_RE.fullmatch(candidate):
            continue
        classes = 0
        if any(ch.islower() for ch in candidate):
            classes += 1
        if any(ch.isupper() for ch in candidate):
            classes += 1
        if any(ch.isdigit() for ch in candidate):
            classes += 1
        if any(not ch.isalnum() for ch in candidate):
            classes += 1
        if classes >= 3 and _shannon_entropy(candidate) >= 3.8:
            return True
    return False


class _CiWorkflowAnalyzer:
    """Stateful indentation-aware YAML analyzer for CI supply-chain hazards."""

    def __init__(self) -> None:
        self._stack: list[tuple[int, str]] = []
        self._saw_pr_target = False
        self._checkout_step_indent: int | None = None

    def reset_hunk(self) -> None:
        self._stack.clear()
        self._checkout_step_indent = None

    def feed(self, text: str, *, is_added: bool) -> list[str]:
        stripped = text.lstrip()
        if not stripped or stripped.startswith("#"):
            return []

        raw_indent = len(text) - len(stripped)
        is_list_item = stripped.startswith("- ") or stripped == "-"
        body = stripped[2:].lstrip() if stripped.startswith("- ") else ("" if stripped == "-" else stripped)
        content_indent = raw_indent + (len(stripped) - len(body)) if is_list_item else raw_indent

        if is_list_item:
            while self._stack and self._stack[-1][0] >= raw_indent:
                self._stack.pop()
            if self._checkout_step_indent is not None and raw_indent < self._checkout_step_indent:
                self._checkout_step_indent = None
        else:
            while self._stack and self._stack[-1][0] >= content_indent:
                self._stack.pop()
            if self._checkout_step_indent is not None and content_indent < self._checkout_step_indent:
                self._checkout_step_indent = None

        enclosing_key = self._stack[-1][1] if self._stack else ""
        in_env_block = enclosing_key == "env"
        in_permissions_block = enclosing_key == "permissions"
        in_checkout_with = (
            enclosing_key == "with"
            and self._checkout_step_indent is not None
            and self._stack[-1][0] >= self._checkout_step_indent
        )

        if CI_HAZARD_RULES[0][1].search(text):
            self._saw_pr_target = True

        hits: list[str] = []
        if is_added:
            for rule_name, pattern in CI_HAZARD_RULES:
                if not pattern.search(text):
                    continue
                if rule_name == "workflow-script-injection":
                    env_match = _ENV_KEY_BINDING_RE.match(body)
                    if in_env_block and env_match and env_match.group(1).lower() not in _UNSAFE_SCRIPT_KEYS:
                        continue
                hits.append(rule_name)
            if in_permissions_block and _BROAD_WRITE_PERM_RE.match(body):
                hits.append("workflow-broad-write-permission")
            if self._saw_pr_target and in_checkout_with and _CHECKOUT_HEAD_REF_RE.match(body):
                hits.append("workflow-pr-target-head-checkout")

        if _CHECKOUT_USES_RE.match(body):
            self._checkout_step_indent = content_indent

        key_match = _YAML_KEY_LINE_RE.match(body)
        if key_match:
            key_name = key_match.group(1).lower()
            rest_val = key_match.group(2).strip()
            if rest_val.startswith("#"):
                rest_val = ""
            if rest_val in {"", "|", "|-", "|+", ">", ">-", ">+"}:
                self._stack.append((content_indent, key_name))
                if key_name == "uses" and _CHECKOUT_USES_RE.match(body):
                    self._checkout_step_indent = content_indent
        return hits


def _detect_ci_hazards(added_text: str) -> list[str]:
    return _CiWorkflowAnalyzer().feed(added_text, is_added=True)


@dataclass(frozen=True, slots=True)
class SecretAlert:
    """Line-level pointer for an accidental credential or sensitive file addition."""

    file: str
    line: int
    rule: str


@dataclass(frozen=True, slots=True)
class CiHazard:
    """Line-level pointer for a risky CI/workflow supply-chain pattern."""

    file: str
    line: int
    rule: str


@dataclass(frozen=True, slots=True)
class FileStat:
    """Per-file line count and structural role summary from git diff."""

    path: str
    additions: int
    deletions: int
    is_test: bool
    role: str = "source"
    is_binary: bool = False


@dataclass(frozen=True, slots=True)
class GitDiffBundle:
    """Bounded, redacted git diff plus generic PR hygiene stats."""

    diff_text: str
    stat_text: str
    base_ref: str
    head_sha: str
    changed_files: int
    diff_bytes: int
    diff_sha256: str
    truncated: bool
    skipped_sensitive: int
    additions: int
    deletions: int
    size_label: str
    source_files: int
    test_files: int
    top_files: tuple[FileStat, ...]
    sensitive_files: tuple[str, ...]
    secret_alerts: tuple[SecretAlert, ...]
    all_files: tuple[FileStat, ...] = ()
    docs_files: int = 0
    ci_files: int = 0
    binary_files: int = 0
    submodule_files: int = 0
    lockfiles_changed: int = 0
    total_secret_alerts: int = 0
    raw_truncated: bool = False
    shallow_clone: bool = False
    test_net_deletions: int = 0
    ci_paths: tuple[str, ...] = ()
    ci_hazards: tuple[CiHazard, ...] = ()
    total_ci_hazards: int = 0


@dataclass(frozen=True, slots=True)
class CheckOutcome:
    """Raw process observation for an optional user-supplied check command."""

    command: str
    exit_code: int
    duration_ms: int
    stdout_sha256: str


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


def _unquote_git_path(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        inner = text[1:-1]
        out = bytearray()
        idx = 0
        while idx < len(inner):
            ch = inner[idx]
            if ch == "\\" and idx + 1 < len(inner):
                nxt = inner[idx + 1]
                if nxt in "01234567" and idx + 3 < len(inner):
                    octal = inner[idx + 1 : idx + 4]
                    if all(c in "01234567" for c in octal):
                        out.append(int(octal, 8))
                        idx += 4
                        continue
                esc_map = {"n": 10, "r": 13, "t": 9, "\\": 92, '"': 34}
                if nxt in esc_map:
                    out.append(esc_map[nxt])
                    idx += 2
                    continue
            out.extend(ch.encode("utf-8"))
            idx += 1
        return out.decode("utf-8", errors="replace")
    return text


def _normalize_rel_path(raw: str) -> str:
    normalized = _unquote_git_path(raw)
    if normalized.startswith(("a/", "b/")):
        normalized = normalized[2:]
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/")


def _is_sensitive_or_lockfile(rel_path: str, extra_excludes: tuple[str, ...]) -> tuple[bool, bool, bool]:
    """Return (should_exclude, is_sensitive, is_lockfile)."""
    normalized = _normalize_rel_path(rel_path)
    name = Path(normalized).name
    lower_name = name.lower()
    lower_path = normalized.lower()
    if lower_name not in SAFE_ENV_TEMPLATE_NAMES:
        for pattern in SENSITIVE_BASENAME_GLOBS:
            if fnmatch.fnmatch(lower_name, pattern) or fnmatch.fnmatch(lower_path, pattern):
                return True, True, False
    if name in LOCKFILE_BASENAMES:
        return True, False, True
    for pattern in extra_excludes:
        if fnmatch.fnmatch(normalized, pattern) or fnmatch.fnmatch(name, pattern):
            return True, False, False
    return False, False, False


def _classify_file_role(rel_path: str, *, is_binary: bool = False, is_submodule: bool = False) -> str:
    if is_submodule:
        return "submodule"
    if is_binary:
        return "binary"
    normalized = _normalize_rel_path(rel_path)
    if CI_WORKFLOW_PATH_RE.search(normalized):
        return "ci"
    if GENERIC_TEST_PATH_RE.search(normalized):
        return "test"
    p = Path(normalized)
    lower_name = p.name.lower()
    lower_parts = tuple(part.lower() for part in p.parts)
    if (
        lower_name in DOCS_META_BASENAMES
        or p.suffix.lower() in DOCS_META_SUFFIXES
        or (len(lower_parts) >= 2 and lower_parts[0] in {"docs", "doc"})
    ):
        return "docs"
    if GENERATED_PATH_RE.search(normalized):
        return "generated"
    return "source"


def _run_git(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *GIT_SAFE_CONFIG_ARGS, *args],
        cwd=workspace,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=DEFAULT_GIT_TIMEOUT_SECONDS,
        shell=False,
        check=False,
    )


def _run_git_bytes(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *GIT_SAFE_CONFIG_ARGS, *args],
        cwd=workspace,
        capture_output=True,
        timeout=DEFAULT_GIT_TIMEOUT_SECONDS,
        shell=False,
        check=False,
    )


def _ref_exists(workspace: Path, ref: str) -> bool:
    proc = _run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    return proc.returncode == 0


def _is_shallow_repo(workspace: Path) -> bool:
    proc = _run_git(workspace, ["rev-parse", "--is-shallow-repository"])
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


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


def _resolve_diff_range(
    workspace: Path,
    *,
    base_ref: str,
) -> tuple[str, list[str], bool]:
    """Return (resolved_base_label, range_args_or_empty_for_show, is_shallow_fallback)."""
    if base_ref:
        safe_ref = validate_git_ref(base_ref)
        if not _ref_exists(workspace, safe_ref):
            raise ValueError(
                "Could not resolve diff-base-ref in git history; "
                "ensure actions/checkout uses fetch-depth: 0."
            )
        mb = _run_git(workspace, ["merge-base", safe_ref, "HEAD"])
        if mb.returncode == 0 and mb.stdout.strip():
            return safe_ref, [f"{safe_ref}...HEAD"], False
        return safe_ref, [safe_ref, "HEAD"], False

    candidates: list[tuple[str, str]] = []
    gh_base = os.environ.get("GITHUB_BASE_REF", "").strip()
    if gh_base:
        try:
            safe_gh_base = validate_git_ref(gh_base)
            candidates.append((f"origin/{safe_gh_base}", f"origin/{safe_gh_base}"))
            candidates.append((safe_gh_base, safe_gh_base))
        except ValueError:
            pass

    event_sha = _event_base_sha()
    if event_sha:
        candidates.append((event_sha[:12], event_sha))

    candidates.append(("HEAD~1", "HEAD~1"))

    for label, ref in candidates:
        if _ref_exists(workspace, ref):
            mb = _run_git(workspace, ["merge-base", ref, "HEAD"])
            if mb.returncode == 0 and mb.stdout.strip():
                return label, [f"{ref}...HEAD"], False
            return label, [ref, "HEAD"], False

    shallow = _is_shallow_repo(workspace)
    if _ref_exists(workspace, "HEAD"):
        return "HEAD", [], shallow
    raise ValueError("Could not read git diff from workspace; check actions/checkout step.")


def resolve_base_commit(workspace: Path, base_ref: str = "") -> str:
    """The commit where this change left its base, or an empty string when git cannot tell."""
    _label, range_args, _shallow = _resolve_diff_range(workspace, base_ref=base_ref)
    if not range_args:
        return ""
    ref = range_args[0].removesuffix("...HEAD")
    merge_base = _run_git(workspace, ["merge-base", ref, "HEAD"])
    if merge_base.returncode == 0 and merge_base.stdout.strip():
        return merge_base.stdout.split()[0]
    return ""


def _collect_numstat(
    workspace: Path,
    *,
    range_args: list[str],
    include_paths: tuple[str, ...],
) -> list[tuple[str, str, int, int, bool]]:
    """Return [(new_path, old_path, additions, deletions, is_binary)] covering 100% of changed files."""
    tail = ["--", *include_paths] if include_paths else ["--"]
    if range_args:
        args = ["diff", "--numstat", "-z", "-M", *range_args, *tail]
    else:
        args = ["show", "--format=", "--numstat", "-z", "-M", "HEAD", *tail]
    proc = _run_git_bytes(workspace, args)
    if proc.returncode != 0 or not proc.stdout:
        return []
    out: list[tuple[str, str, int, int, bool]] = []
    tokens = proc.stdout.split(b"\x00")
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if not token:
            idx += 1
            continue
        parts = token.split(b"\t", 2)
        if len(parts) != 3:
            idx += 1
            continue
        add_b, del_b, path_b = parts
        old_rel = ""
        if path_b == b"" and idx + 2 < len(tokens):
            old_rel = _normalize_rel_path(tokens[idx + 1].decode("utf-8", errors="replace"))
            rel = _normalize_rel_path(tokens[idx + 2].decode("utf-8", errors="replace"))
            idx += 3
        else:
            rel = _normalize_rel_path(path_b.decode("utf-8", errors="replace"))
            idx += 1
        if not rel and not old_rel:
            continue
        is_bin = add_b == b"-" or del_b == b"-"
        add_n = 0 if is_bin else int(add_b)
        del_n = 0 if is_bin else int(del_b)
        out.append((rel, old_rel, add_n, del_n, is_bin))
    return out


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _resolve_raw_diff(
    workspace: Path,
    *,
    range_args: list[str],
    include_paths: tuple[str, ...],
) -> tuple[str, bool]:
    """Return (raw_unified_diff_bounded, raw_truncated) via streaming bounded reads."""
    common_flags = ["--no-color", "--no-ext-diff", "--no-textconv", "--unified=3", "-M"]
    tail = ["--", *include_paths] if include_paths else ["--"]
    if range_args:
        cmd = ["git", *GIT_SAFE_CONFIG_ARGS, "diff", *common_flags, *range_args, *tail]
    else:
        cmd = ["git", *GIT_SAFE_CONFIG_ARGS, "show", "--format=", *common_flags, "HEAD", *tail]
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=(os.name != "nt"),
        )
    except OSError as exc:
        raise ValueError("Could not read git diff from workspace; check actions/checkout step.") from exc

    chunks: list[bytes] = []
    seen = 0
    raw_truncated = False
    stdout = proc.stdout
    assert stdout is not None

    def _drain() -> None:
        nonlocal seen, raw_truncated
        try:
            while True:
                chunk = stdout.read(65_536)
                if not chunk:
                    break
                remaining = MAX_RAW_DIFF_BYTES - seen
                if len(chunk) > remaining:
                    if remaining > 0:
                        chunks.append(chunk[:remaining])
                        seen += remaining
                    raw_truncated = True
                    _kill_process_tree(proc)
                    break
                chunks.append(chunk)
                seen += len(chunk)
        except OSError:
            pass
        finally:
            stdout.close()

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    try:
        proc.wait(timeout=DEFAULT_GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        _kill_process_tree(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        reader.join(timeout=2.0)
        raise ValueError("Git diff timed out; check diff-paths or repository size.") from exc
    reader.join(timeout=5.0)

    if not raw_truncated and proc.returncode != 0:
        raise ValueError("Could not read git diff from workspace; check actions/checkout step.")
    bounded = b"".join(chunks).decode("utf-8", errors="replace")
    return bounded, raw_truncated


def _pr_size_label(total_lines: int) -> str:
    if total_lines <= 10:
        return "XS"
    if total_lines <= 100:
        return "S"
    if total_lines <= 300:
        return "M"
    if total_lines <= 800:
        return "L"
    return "XL"


def _extract_diff_git_fallback_path(header_line: str) -> str:
    rest = header_line[len("diff --git ") :]
    # Exact symmetric split handles unquoted paths containing " b/" (e.g. "dir b/file.py").
    if rest.startswith("a/") and (len(rest) - 1) % 2 == 0:
        half = (len(rest) - 1) // 2
        if rest[half] == " " and rest[half + 1 :].startswith("b/") and rest[2:half] == rest[half + 3 :]:
            return _normalize_rel_path(rest[half + 1 :])
    # Fast path for standard unquoted "a/<path> b/<path>" including spaces in path.
    if rest.startswith("a/") and " b/" in rest:
        _, _, b_part = rest.rpartition(" b/")
        if b_part:
            return _normalize_rel_path("b/" + b_part)
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split(" ")
    if len(tokens) >= 2:
        return _normalize_rel_path(tokens[-1])
    return ""


def _analyze_and_filter_diff(
    raw_diff: str,
    extra_excludes: tuple[str, ...],
    numstat_entries: list[tuple[str, str, int, int, bool]],
) -> tuple[str, list[FileStat], list[str], list[SecretAlert], int, int, list[CiHazard]]:
    """Filter sensitive/excluded files and collect per-file line counts, secret alerts, and CI hazards.

    Returns (kept_diff, file_stats, sensitive_files, secret_alerts, lockfiles_changed, submodule_count, ci_hazards).
    """
    kept_chunks: list[str] = []
    parsed_stats: dict[str, FileStat] = {}
    sensitive_seen: dict[str, None] = {}
    lockfiles_seen: set[str] = set()
    secret_alerts: list[SecretAlert] = []
    ci_hazards: list[CiHazard] = []
    submodule_paths: set[str] = set()

    current_lines: list[str] = []
    current_path = ""
    current_a_path = ""
    current_add = 0
    current_del = 0
    current_line_no = 0
    current_is_binary = False
    current_is_submodule = False
    current_pending_alerts: list[tuple[int, str]] = []
    current_pending_ci_hazards: list[tuple[int, str]] = []
    ci_analyzer = _CiWorkflowAnalyzer()

    def record_sensitive(path: str) -> None:
        if path and path not in sensitive_seen:
            sensitive_seen[path] = None
            secret_alerts.append(SecretAlert(file=path, line=1, rule="sensitive-file-modified"))

    def flush() -> None:
        if not current_lines:
            return
        effective_path = current_path or current_a_path
        exclude, sensitive, is_lock = _is_sensitive_or_lockfile(effective_path, extra_excludes)
        if not sensitive and current_a_path and current_a_path != effective_path:
            _, a_sens, _ = _is_sensitive_or_lockfile(current_a_path, extra_excludes)
            if a_sens:
                record_sensitive(current_a_path)
                exclude = True
                sensitive = True
        if is_lock and effective_path:
            lockfiles_seen.add(effective_path)
        if current_is_submodule and effective_path:
            submodule_paths.add(effective_path)
        if sensitive:
            record_sensitive(effective_path)
        else:
            # Always record added-line credential alerts even for excluded/lockfile hunks!
            for ln_no, rule_name in current_pending_alerts:
                if effective_path:
                    secret_alerts.append(SecretAlert(file=effective_path, line=ln_no, rule=rule_name))
        if exclude:
            return
        kept_chunks.append("\n".join(current_lines))
        if effective_path:
            role = _classify_file_role(
                effective_path,
                is_binary=current_is_binary,
                is_submodule=current_is_submodule,
            )
            if role == "ci":
                for ln_no, rule_name in current_pending_ci_hazards:
                    ci_hazards.append(CiHazard(file=effective_path, line=ln_no, rule=rule_name))
            parsed_stats[effective_path] = FileStat(
                path=effective_path,
                additions=current_add,
                deletions=current_del,
                is_test=(role == "test"),
                role=role,
                is_binary=current_is_binary,
            )

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            flush()
            current_lines = [line]
            current_path = _extract_diff_git_fallback_path(line)
            current_a_path = ""
            current_add = 0
            current_del = 0
            current_line_no = 0
            current_is_binary = False
            current_is_submodule = False
            current_pending_alerts = []
            current_pending_ci_hazards = []
            ci_analyzer = _CiWorkflowAnalyzer()
            continue
        if not current_lines:
            continue
        current_lines.append(line)
        if line.startswith("--- "):
            src = line[4:].strip()
            if src != "/dev/null":
                current_a_path = _normalize_rel_path(src)
            continue
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                current_path = _normalize_rel_path(target)
            elif current_a_path:
                current_path = current_a_path
            continue
        if line.startswith("rename to "):
            current_path = _normalize_rel_path(line[len("rename to ") :])
            continue
        if line.startswith("rename from "):
            current_a_path = _normalize_rel_path(line[len("rename from ") :])
            continue
        if line.startswith("Binary files ") or line == "GIT binary patch":
            current_is_binary = True
            continue
        if line.startswith("+Subproject commit ") or line.startswith("-Subproject commit "):
            current_is_submodule = True
            continue
        hunk = HUNK_RE.match(line)
        if hunk:
            current_line_no = int(hunk.group(1))
            ci_analyzer.reset_hunk()
            continue
        if line.startswith("+") and not line.startswith("+++"):
            current_add += 1
            added_text = line[1:]
            matched_vendor = False
            for rule_name, pattern in CREDENTIAL_RULES:
                if pattern.search(added_text):
                    current_pending_alerts.append((max(1, current_line_no), rule_name))
                    matched_vendor = True
                    break
            if not matched_vendor and _detect_high_entropy_secret(added_text):
                current_pending_alerts.append(
                    (max(1, current_line_no), "generic-high-entropy-secret")
                )
            for hazard_rule in ci_analyzer.feed(added_text, is_added=True):
                current_pending_ci_hazards.append((max(1, current_line_no), hazard_rule))
            current_line_no += 1
        elif line.startswith("-") and not line.startswith("---"):
            current_del += 1
        elif line.startswith(" "):
            ci_analyzer.feed(line[1:], is_added=False)
            if current_line_no > 0:
                current_line_no += 1
        elif current_line_no > 0:
            current_line_no += 1

    flush()

    # Reconcile against 100% full-repo numstat so files beyond MAX_RAW_DIFF_BYTES are never dropped!
    for rel, old_rel, add_n, del_n, is_bin in numstat_entries:
        exclude, sensitive, is_lock = _is_sensitive_or_lockfile(rel, extra_excludes)
        if not sensitive and old_rel and old_rel != rel:
            _, old_sens, _ = _is_sensitive_or_lockfile(old_rel, extra_excludes)
            if old_sens:
                record_sensitive(old_rel)
                exclude = True
                sensitive = True
        if is_lock:
            lockfiles_seen.add(rel)
        if sensitive:
            record_sensitive(rel)
            continue
        if exclude:
            continue
        if rel not in parsed_stats:
            role = _classify_file_role(rel, is_binary=is_bin, is_submodule=(rel in submodule_paths))
            parsed_stats[rel] = FileStat(
                path=rel,
                additions=add_n,
                deletions=del_n,
                is_test=(role == "test"),
                role=role,
                is_binary=is_bin,
            )

    file_stats = list(parsed_stats.values())
    return (
        "\n".join(kept_chunks),
        file_stats,
        list(sensitive_seen.keys()),
        secret_alerts,
        len(lockfiles_seen),
        len(submodule_paths),
        ci_hazards,
    )


def _redact_pem_blocks_linear(text: str) -> str:
    """Linear-time stateful PEM private-key redaction (handles unclosed truncated blocks)."""
    out: list[str] = []
    in_key = False
    for line in text.splitlines(keepends=True):
        if in_key:
            if line.startswith("diff --git "):
                in_key = False
                out.append(line)
            elif _PEM_END_RE.search(line):
                in_key = False
            continue
        if _PEM_BEGIN_RE.search(line):
            in_key = True
            prefix = "+" if line.startswith("+") else ("-" if line.startswith("-") else "")
            ending = "\n" if line.endswith("\n") else ""
            out.append(f"{prefix}[REDACTED PRIVATE KEY]{ending}")
            if _PEM_END_RE.search(line):
                in_key = False
            continue
        out.append(line)
    return "".join(out)


def redact_secrets(text: str, runtime_secrets: Iterable[str]) -> str:
    redacted = _redact_pem_blocks_linear(text)
    for secret in runtime_secrets:
        if secret and len(secret) >= 6:
            redacted = redacted.replace(secret, "[REDACTED]")
    for pattern in REDACTION_PATTERNS:
        if pattern.groups == 2:
            redacted = pattern.sub(r"\1[REDACTED]\2", redacted)
        elif pattern.groups == 1:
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
    """Collect a bounded, redacted unified git diff plus generic file statistics."""
    if not MIN_DIFF_MAX_BYTES <= max_bytes <= MAX_DIFF_MAX_BYTES:
        raise ValueError(
            f"diff-max-bytes must be between {MIN_DIFF_MAX_BYTES} and {MAX_DIFF_MAX_BYTES}."
        )
    rev_proc = _run_git(workspace, ["rev-parse", "HEAD"])
    head_sha = rev_proc.stdout.strip() if rev_proc.returncode == 0 else "unknown"

    resolved_base, range_args, shallow_clone = _resolve_diff_range(workspace, base_ref=base_ref)
    numstat_entries = _collect_numstat(
        workspace,
        range_args=range_args,
        include_paths=include_paths,
    )
    raw_diff, raw_truncated = _resolve_raw_diff(
        workspace,
        range_args=range_args,
        include_paths=include_paths,
    )
    (
        filtered_diff,
        file_stats,
        sensitive_files,
        secret_alerts,
        lockfiles_changed,
        submodule_files,
        ci_hazards,
    ) = _analyze_and_filter_diff(raw_diff, exclude_patterns, numstat_entries)
    sanitized = redact_secrets(filtered_diff, runtime_secrets)
    stat_lines = [f"- {item.path} (+{item.additions}/-{item.deletions})" for item in file_stats[:50]]
    if len(file_stats) > 50:
        stat_lines.append(f"- ... ({len(file_stats) - 50} more file(s))")
    stat_text = "\n".join(stat_lines)

    bounded_diff, truncated = _truncate_utf8(sanitized, max_bytes)
    encoded = bounded_diff.encode("utf-8")
    total_add = sum(item.additions for item in file_stats)
    total_del = sum(item.deletions for item in file_stats)
    test_count = sum(1 for item in file_stats if item.role == "test")
    docs_count = sum(1 for item in file_stats if item.role == "docs")
    ci_items = [item for item in file_stats if item.role == "ci"]
    ci_count = len(ci_items)
    binary_count = sum(1 for item in file_stats if item.is_binary)
    source_count = sum(1 for item in file_stats if item.role == "source")

    source_add = sum(item.additions for item in file_stats if item.role == "source")
    test_add = sum(item.additions for item in file_stats if item.role == "test")
    test_del = sum(item.deletions for item in file_stats if item.role == "test")
    test_net_deletions = max(0, test_del - test_add) if source_add > 0 else 0

    top_files = tuple(
        sorted(file_stats, key=lambda item: item.additions + item.deletions, reverse=True)[:10]
    )

    return GitDiffBundle(
        diff_text=bounded_diff,
        stat_text=stat_text,
        base_ref=resolved_base,
        head_sha=head_sha,
        changed_files=len(file_stats),
        diff_bytes=len(encoded),
        diff_sha256=hashlib.sha256(encoded).hexdigest(),
        truncated=truncated or raw_truncated,
        skipped_sensitive=len(sensitive_files),
        additions=total_add,
        deletions=total_del,
        size_label=_pr_size_label(total_add + total_del),
        source_files=source_count,
        test_files=test_count,
        top_files=top_files,
        sensitive_files=tuple(sensitive_files),
        secret_alerts=tuple(secret_alerts[:25]),
        all_files=tuple(file_stats),
        docs_files=docs_count,
        ci_files=ci_count,
        binary_files=binary_count,
        submodule_files=submodule_files,
        lockfiles_changed=lockfiles_changed,
        total_secret_alerts=len(secret_alerts),
        raw_truncated=raw_truncated,
        shallow_clone=shallow_clone,
        test_net_deletions=test_net_deletions,
        ci_paths=tuple(item.path for item in ci_items),
        ci_hazards=tuple(ci_hazards[:25]),
        total_ci_hazards=len(ci_hazards),
    )


def format_diff_context(bundle: GitDiffBundle) -> str:
    """Format the sanitized diff bundle as a plain-text global_context block."""
    header = [
        "=== GIT DIFF METADATA ===",
        f"base_ref: {bundle.base_ref}",
        f"head_sha: {bundle.head_sha[:12]}",
        f"changed_files: {bundle.changed_files}",
        f"additions: {bundle.additions}",
        f"deletions: {bundle.deletions}",
        f"diff_bytes: {bundle.diff_bytes}",
        f"truncated: {str(bundle.truncated).lower()}",
    ]
    if bundle.skipped_sensitive > 0:
        header.append(f"sensitive_files_excluded: {bundle.skipped_sensitive}")
    if bundle.ci_files > 0:
        header.append(f"ci_files_changed: {bundle.ci_files}")
    if bundle.stat_text:
        header.extend(["", "=== CHANGED FILES ===", bundle.stat_text])
    if bundle.diff_text.strip():
        header.extend(["", "=== UNIFIED DIFF ===", bundle.diff_text])
    else:
        header.extend(["", "=== UNIFIED DIFF ===", "(no non-excluded diff changes)"])
    return "\n".join(header)


def sanitized_check_env() -> dict[str, str]:
    """Strip action credentials and GitHub tokens before running untrusted PR check commands."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AO_") and key not in STRIPPED_CHECK_ENV_EXACT
    }


def split_command(command: str) -> list[str]:
    """Split one command for shell=False. Refuses shell operators and substitution."""
    stripped = command.strip()
    if not stripped:
        raise ValueError("check-command must not be empty.")
    if "`" in stripped or "$(" in stripped or "\n" in stripped or "\r" in stripped:
        raise ValueError("check-command cannot include shell substitution or newlines.")
    try:
        if os.name == "nt":
            raw_argv = shlex.split(stripped, posix=False)
            argv = [
                tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in {'"', "'"} else tok
                for tok in raw_argv
            ]
        else:
            argv = shlex.split(stripped)
    except ValueError as exc:
        raise ValueError("check-command has invalid shell quoting.") from exc
    if not argv or any(token in UNSAFE_SHELL_TOKENS for token in argv):
        raise ValueError("check-command must be a single command without shell operators.")
    return argv


def run_check_command(
    workspace: Path,
    command: str,
    *,
    timeout_seconds: int = DEFAULT_CHECK_TIMEOUT_SECONDS,
    extra_env: Mapping[str, str] | None = None,
    argv: list[str] | None = None,
) -> CheckOutcome:
    """Execute one optional check command with shell=False, stripped secret env, and bounded hashing."""
    argv = split_command(command) if argv is None else argv
    started = time.monotonic()
    digest = hashlib.sha256()
    child_env = {**sanitized_check_env(), **(extra_env or {})}
    try:
        proc = subprocess.Popen(
            argv,
            cwd=workspace,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            start_new_session=(os.name != "nt"),
        )
        assert proc.stdout is not None
        stdout_pipe = proc.stdout

        def _drain_stdout() -> None:
            seen = 0
            while True:
                chunk = stdout_pipe.read(65_536)
                if not chunk:
                    break
                if seen < MAX_CHECK_OUTPUT_BYTES:
                    take = chunk[: MAX_CHECK_OUTPUT_BYTES - seen]
                    digest.update(take)
                    seen += len(take)

        reader = threading.Thread(target=_drain_stdout, daemon=True)
        reader.start()
        try:
            exit_code = proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            if os.name != "nt":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
            else:
                proc.kill()
            proc.wait(timeout=5)
            reader.join(timeout=2.0)
            exit_code = 124
            digest.update(f"Command timed out after {timeout_seconds}s.".encode())
        finally:
            reader.join(timeout=2.0)
            stdout_pipe.close()
    except FileNotFoundError:
        exit_code = 127
        digest.update(f"Executable not found: {argv[0]}".encode())

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return CheckOutcome(
        command=command.strip(),
        exit_code=exit_code,
        duration_ms=elapsed_ms,
        stdout_sha256=digest.hexdigest(),
    )
