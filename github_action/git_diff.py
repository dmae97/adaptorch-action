"""Safe git diff collection, PR diff stats, secret scanning, and check execution (stdlib only).

Contains only standard git plumbing, open-source credential regex redaction,
and generic process execution. Zero proprietary AdaptOrch algorithms or scoring live here.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

DEFAULT_DIFF_MAX_BYTES = 12_288
MIN_DIFF_MAX_BYTES = 1_024
MAX_DIFF_MAX_BYTES = 524_288
MAX_RAW_DIFF_BYTES = 4 * 1024 * 1024
MAX_CHECK_OUTPUT_BYTES = 16 * 1024 * 1024
DEFAULT_GIT_TIMEOUT_SECONDS = 30
DEFAULT_CHECK_TIMEOUT_SECONDS = 300
CHECK_OUTPUT_GRACE_SECONDS = 10  # @actions/exec waits as long for the output of a command that has ended

GIT_SAFE_CONFIG_ARGS: tuple[str, ...] = (
    "-c",
    "core.quotepath=false",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "log.showRoot=true",  # or "git show" prints no diff for the first commit
    "--no-pager",
)
GIT_SHOW_ARGS: tuple[str, ...] = ("show", "--no-show-signature", "--format=")

GIT_REF_RE = re.compile(r"^[A-Za-z0-9_./~^][A-Za-z0-9_./~^-]{0,127}\Z")
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
SUBMODULE_MODE_RE = re.compile(r"^(?:index \S+|(?:new|deleted) file mode) 160000\Z")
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
    r"(?-i:(?:^|/)(?:tests\.py|tests?\.[cm]?[jt]sx?)$)|"  # tests.py of a Django app, test.js next to index.js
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

SAFE_ENV_TEMPLATE_RE = re.compile(  # .env.example, and .env.local.example as Next.js projects name it
    r"\.env(?:\.[a-z0-9_-]+)*\.(?:example|sample|template|dist|schema|defaults)"
)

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

# A database password that is only a variable or a placeholder. A default, as in ${PW:-secret}, can be a real one,
# and people leave the brackets of a template around a real one: a digit inside <...> or [...] counts as real.
_NO_PASSWORD = (
    r"(?:\$\{(?:(?:[\w.$()\['\"\]!]|\?(?=\.)){1,200}|(?:env|ssm|self|opt|param):[\w./][\w./-]{0,200})\}|"
    r"\$?\{\{[^{}@\s,|]{1,200}\}\}|#?\{[^{}:@\s,|]{1,200}\}|\$\([^()@\s]{1,200}\)|"
    r"\$(?:[A-Za-z_]{1,200}|[A-Z_][A-Z0-9_]{1,200}|env:\w{1,200})|%\(\w{1,200}\)s|%[A-Z_][A-Z0-9_]{0,200}%|"
    r"<[^<>@\s0-9]{1,200}>|\[[^\[\]@\s0-9]{1,200}\]|"
    r"[A-Z_-]{0,40}PASSWORD[A-Z_-]{0,40}|\*{8,200})"
)

# re.ASCII, or a key that touches a Korean or Chinese letter is not seen. (?a:...) does it for the border alone.
CREDENTIAL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key-header", _PEM_BEGIN_RE),
    # Without a known prefix there must be a digit or a capital letter. The long class names of scikit-learn, such as
    # sk-toggleable__label, have none. The range at the start holds letters with accents: a Polish or Swedish word can
    # end in "sk" after one.
    (
        "api-key-sk",
        re.compile(
            r"(?<![\w\u00c0-\u036f])sk-(?:proj-|ant-|live-|(?=[a-z_-]{0,60}[A-Z0-9]))[A-Za-z0-9_-]{20,}\b", re.ASCII
        ),
    ),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr|github_pat)_[A-Za-z0-9_]{20,}\b", re.ASCII)),
    ("adaptorch-token", re.compile(r"\bado_(?:live|prod)_[A-Za-z0-9_-]{12,}\b", re.ASCII)),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", re.ASCII)),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35,}\b", re.ASCII)),
    ("slack-token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b", re.ASCII)),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b", re.ASCII)),
    ("groq-api-key", re.compile(r"\bgsk_[0-9A-Za-z]{24,}\b", re.ASCII)),
    ("hf-token", re.compile(r"\bhf_[0-9A-Za-z]{24,}\b", re.ASCII)),
    ("npm-token", re.compile(r"\bnpm_[0-9A-Za-z]{24,}\b", re.ASCII)),
    ("pypi-token", re.compile(r"\bpypi-(?=[a-z_-]{0,60}[A-Z0-9])[0-9A-Za-z_-]{24,}\b", re.ASCII)),
    ("gitlab-token", re.compile(r"\bglpat-[0-9A-Za-z_-]{20,}\b", re.ASCII)),
    (
        "db-uri-password",
        re.compile(
            r"(?a:\b)(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:"
            rf"(?!{_NO_PASSWORD}@)[^@\s]{{8,2048}}@"
        ),
    ),
)

REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:proj-|ant-|live-)?[A-Za-z0-9_-]{20,}\b", re.ASCII),
    re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr|github_pat)_[A-Za-z0-9_]{20,}\b", re.ASCII),
    re.compile(r"\bado_(?:live|prod|test|mock)?_?[A-Za-z0-9_-]{12,}\b", re.ASCII),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", re.ASCII),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35,}\b", re.ASCII),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b", re.ASCII),
    re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b", re.ASCII),
    re.compile(r"\bgsk_[0-9A-Za-z]{24,}\b", re.ASCII),
    re.compile(r"\bhf_[0-9A-Za-z]{24,}\b", re.ASCII),
    re.compile(r"\bnpm_[0-9A-Za-z]{24,}\b", re.ASCII),
    re.compile(r"\bpypi-[0-9A-Za-z_-]{24,}\b", re.ASCII),
    re.compile(r"\bglpat-[0-9A-Za-z_-]{20,}\b", re.ASCII),
    re.compile(r"((?a:\b)(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:)[^@\s]{8,2048}(@)"),
    re.compile(r"(?i)((?a:\b)Authorization\s*:\s*Bearer\s+)[^\s\"']+"),
    re.compile(r"(?i)((?a:\b)(?:api[_-]?key|secret|token|password)\s*[=:]\s*[\"']?)[^\s\"']{12,}"),
)


@dataclass(frozen=True, slots=True)
class SecretAlert:
    """Line-level pointer for an accidental credential or sensitive file addition."""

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
    paths_limited: bool = False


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
        if field_name == "diff-paths" and token.startswith("!"):  # Git would look for a file with this name
            raise ValueError("diff-paths names the paths to scan and cannot leave one out with '!'.")
        if (
            token.startswith(("-", "/", ":"))
            or "\x00" in token
            or ".." in Path(token).parts
        ):
            raise ValueError(f"{field_name} entries must be safe workspace-relative paths.")
        validated.append(token)
    return tuple(validated)


def _unquote_git_path(raw: str) -> str:
    text = raw.removesuffix("\t")  # Git ends a header name that holds a space with a tab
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
                esc_map = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, "\\": 92, '"': 34}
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
    name = Path(rel_path).name
    # Some names only look different, such as ".env\r" from a script with Windows line ends.
    lower_path = rel_path.strip().strip('"').lower()
    lower_name = Path(lower_path).name.strip().strip("\"'").strip()
    # A workflow such as secrets-scan.yml holds no secrets. The rules for keys still read its added lines.
    if not SAFE_ENV_TEMPLATE_RE.fullmatch(lower_name) and not CI_WORKFLOW_PATH_RE.search(rel_path):
        for pattern in SENSITIVE_BASENAME_GLOBS:
            if fnmatch.fnmatch(lower_name, pattern) or fnmatch.fnmatch(lower_path, pattern):
                return True, True, False
    if name in LOCKFILE_BASENAMES:
        return True, False, True
    for pattern in extra_excludes:
        if fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(name, pattern):
            return True, False, False
    return False, False, False


def _classify_file_role(rel_path: str, *, is_binary: bool = False, is_submodule: bool = False) -> str:
    if is_submodule:
        return "submodule"
    if is_binary:
        return "binary"
    if CI_WORKFLOW_PATH_RE.search(rel_path):
        return "ci"
    if GENERIC_TEST_PATH_RE.search(rel_path):
        return "test"
    p = Path(rel_path)
    lower_name = p.name.lower()
    lower_parts = tuple(part.lower() for part in p.parts)
    if (
        lower_name in DOCS_META_BASENAMES
        or p.suffix.lower() in DOCS_META_SUFFIXES
        or (len(lower_parts) >= 2 and lower_parts[0] in {"docs", "doc"})
    ):
        return "docs"
    if GENERATED_PATH_RE.search(rel_path):
        return "generated"
    return "source"


GIT_MISSING = "Git was not found on the runner. Install it before the actions/checkout step."


def _git_too_slow(args: list[str]) -> ValueError:
    advice = "; narrow diff-paths" if args[0] in ("diff", "show") else ""
    return ValueError(f"git {args[0]} did not finish within {DEFAULT_GIT_TIMEOUT_SECONDS} seconds{advice}.")


def _run_git(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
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
    except FileNotFoundError:
        raise ValueError(GIT_MISSING) from None
    except subprocess.TimeoutExpired:
        raise _git_too_slow(args) from None


def _run_git_bytes(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", *GIT_SAFE_CONFIG_ARGS, *args],
            cwd=workspace,
            capture_output=True,
            timeout=DEFAULT_GIT_TIMEOUT_SECONDS,
            shell=False,
            check=False,
        )
    except FileNotFoundError:
        raise ValueError(GIT_MISSING) from None
    except subprocess.TimeoutExpired:
        raise _git_too_slow(args) from None


def _ref_exists(workspace: Path, ref: str) -> bool:
    proc = _run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    return proc.returncode == 0


def _is_shallow_repo(workspace: Path) -> bool:
    proc = _run_git(workspace, ["rev-parse", "--is-shallow-repository"])
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def _event() -> dict[str, Any]:
    """The event that started the workflow, or an empty dict."""
    try:
        payload = json.loads(Path(os.environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _is_base_checkout(head_sha: str) -> bool:
    """With pull_request_target, GITHUB_SHA is the tip of the default branch, which can also be the head of a release PR."""
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request_target" or head_sha != os.environ.get("GITHUB_SHA"):
        return False
    pr = _event().get("pull_request")
    head = pr.get("head") if isinstance(pr, dict) else None
    return not isinstance(head, dict) or head.get("sha") != head_sha


def _event_base_sha() -> str:
    payload = _event()
    pr = payload.get("pull_request")
    if isinstance(pr, dict):
        base = pr.get("base")
        if isinstance(base, dict):
            sha = base.get("sha")
            if isinstance(sha, str) and HEX_SHA_RE.fullmatch(sha) and set(sha) != {"0"}:
                return sha
    group = payload.get("merge_group")  # the event of a merge queue
    before = group.get("base_sha") if isinstance(group, dict) else payload.get("before")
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
                "Could not resolve diff-base-ref in git history. Name a branch as origin/main, "
                "and ensure actions/checkout uses fetch-depth: 0."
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


def _collect_numstat(
    workspace: Path,
    *,
    range_args: list[str],
    include_paths: tuple[str, ...],
) -> list[tuple[str, int, int, bool]]:
    """Return [(path, additions, deletions, is_binary)] covering 100% of changed files."""
    tail = ["--", *include_paths] if include_paths else ["--"]
    if range_args:
        args = ["diff", "--numstat", "-z", "--no-renames", *range_args, *tail]
    else:
        args = [*GIT_SHOW_ARGS, "--numstat", "-z", "--no-renames", "HEAD", *tail]
    proc = _run_git_bytes(workspace, args)
    if proc.returncode != 0 or not proc.stdout:
        return []
    out: list[tuple[str, int, int, bool]] = []
    for token in proc.stdout.split(b"\x00"):
        if not token:
            continue
        parts = token.split(b"\t", 2)
        if len(parts) != 3:
            continue
        add_b, del_b, path_b = parts
        # numstat -z prints the plain path, so a leading "a/" or "b/" is a real folder here.
        rel = path_b.decode("utf-8", errors="replace")
        if not rel:
            continue
        is_bin = add_b == b"-" or del_b == b"-"
        add_n = 0 if is_bin else int(add_b)
        del_n = 0 if is_bin else int(del_b)
        out.append((rel, add_n, del_n, is_bin))
    return out


def _resolve_raw_diff(
    workspace: Path,
    *,
    range_args: list[str],
    include_paths: tuple[str, ...],
) -> tuple[str, bool]:
    """Return (raw_unified_diff_bounded, raw_truncated)."""
    common_flags = [
        "--no-color", "--no-ext-diff", "--no-textconv", "--unified=3", "--src-prefix=a/", "--dst-prefix=b/",
        "--find-renames", "-l1000", "--submodule=short",  # or a low diff.renameLimit turns a moved file into new lines
    ]
    tail = ["--", *include_paths] if include_paths else ["--"]
    if range_args:
        cmd = ["diff", *common_flags, *range_args, *tail]
    else:
        cmd = [*GIT_SHOW_ARGS, *common_flags, "HEAD", *tail]
    proc = _run_git_bytes(workspace, cmd)
    if proc.returncode != 0:
        raise ValueError("Could not read git diff from workspace; check actions/checkout step.")
    raw_bytes = proc.stdout
    raw_truncated = len(raw_bytes) > MAX_RAW_DIFF_BYTES
    bounded = raw_bytes[:MAX_RAW_DIFF_BYTES].decode("utf-8", errors="replace")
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
    """Read the path of a section without "---" and "+++" lines, such as a binary or an empty file.

    Both halves of the header name the same file, except in a rename, where a "rename to" line follows.
    A search for " b/" would cut a path like "a b/logo.png" in two.
    """
    rest = header_line[len("diff --git ") :]
    middle = len(rest) // 2
    old, new = (_unquote_git_path(half) for half in (rest[:middle], rest[middle + 1 :]))
    return new[2:] if old[2:] == new[2:] else ""


def _analyze_and_filter_diff(
    raw_diff: str,
    extra_excludes: tuple[str, ...],
    numstat_entries: list[tuple[str, int, int, bool]],
) -> tuple[str, list[FileStat], list[str], list[SecretAlert], int, int]:
    """Filter sensitive/excluded files and collect per-file line counts & secret alerts.

    Returns (kept_diff, file_stats, sensitive_files, secret_alerts, lockfiles_changed, submodule_count).
    """
    kept_chunks: list[str] = []
    parsed_stats: dict[str, FileStat] = {}
    sensitive_seen: dict[str, None] = {}
    lockfiles_seen: set[str] = set()
    secret_alerts: list[SecretAlert] = []
    submodule_paths: set[str] = set()

    current_lines: list[str] = []
    current_path = ""
    current_a_path = ""
    current_add = 0
    current_del = 0
    current_line_no = 0
    current_is_binary = False
    current_is_submodule = False
    current_in_hunk = False
    current_pending_alerts: list[tuple[int, str]] = []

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
            # A file replaced by a symbolic link has two sections, one that deletes and one that adds.
            earlier = parsed_stats.get(effective_path)
            parsed_stats[effective_path] = FileStat(
                path=effective_path,
                additions=current_add + (earlier.additions if earlier else 0),
                deletions=current_del + (earlier.deletions if earlier else 0),
                is_test=(role == "test"),
                role=role,
                is_binary=current_is_binary,
            )

    # splitlines() would also cut a changed line at a form feed or a lone carriage return.
    for line in re.split(r"\r?\n", raw_diff.removesuffix("\n").removesuffix("\r")):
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
            current_in_hunk = False
            current_pending_alerts = []
            continue
        if not current_lines:
            continue
        current_lines.append(line)
        hunk = HUNK_RE.match(line)
        if hunk:
            current_in_hunk = True
            current_line_no = int(hunk.group(1))
            continue
        # File headers end at the first hunk. After it, "+++ x" is an added line "++ x".
        if not current_in_hunk:
            if line.startswith("--- "):
                src = line[4:]
                if src != "/dev/null":
                    current_a_path = _normalize_rel_path(src)
            elif line.startswith("+++ "):
                target = line[4:]
                if target != "/dev/null":
                    current_path = _normalize_rel_path(target)
                elif current_a_path:
                    current_path = current_a_path
            elif line.startswith("rename to "):
                current_path = _unquote_git_path(line[len("rename to ") :])  # no "a/" or "b/" prefix here
            elif line.startswith("rename from "):
                current_a_path = _unquote_git_path(line[len("rename from ") :])
            elif line.startswith("Binary files ") or line == "GIT binary patch":
                current_is_binary = True
            elif SUBMODULE_MODE_RE.match(line):
                current_is_submodule = True
            continue
        if current_is_submodule:
            continue
        if line.startswith("+"):
            current_add += 1
            added_text = line[1:]
            for rule_name, pattern in CREDENTIAL_RULES:
                if pattern.search(added_text):
                    current_pending_alerts.append((max(1, current_line_no), rule_name))
                    break
            current_line_no += 1
        elif line.startswith("-"):
            current_del += 1
        elif not line.startswith("\\"):  # "\\ No newline at end of file" is not a line of the file
            current_line_no += 1

    flush()

    # Reconcile against 100% full-repo numstat so files beyond MAX_RAW_DIFF_BYTES are never dropped!
    for rel, add_n, del_n, is_bin in numstat_entries:
        exclude, sensitive, is_lock = _is_sensitive_or_lockfile(rel, extra_excludes)
        if is_lock:
            lockfiles_seen.add(rel)
        if sensitive:
            record_sensitive(rel)
            continue
        if exclude:
            continue
        known = parsed_stats.get(rel)
        # The diff has no "Binary files" line for one that only moves or gets a new mode.
        if known is None or (is_bin and not (known.is_binary or known.additions or known.deletions)):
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
    if rev_proc.returncode != 0 and "safe.directory" in rev_proc.stderr:
        raise ValueError(
            "Git does not trust the workspace because another user owns it, as in a container job. Run this in an "
            "earlier step: git config --global --add safe.directory \"$GITHUB_WORKSPACE\""
        )
    head_sha = rev_proc.stdout.strip() if rev_proc.returncode == 0 else "unknown"
    if _is_base_checkout(head_sha):
        raise ValueError(
            "With pull_request_target the checkout holds the default branch, not the pull request, so there is nothing "
            "to check. In the workflow, use the pull_request event."
        )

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
        paths_limited=bool(include_paths),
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


def _sanitized_check_env() -> dict[str, str]:
    """Strip action credentials and GitHub tokens before running untrusted PR check commands."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AO_") and key not in STRIPPED_CHECK_ENV_EXACT
    }


def _hash_output(stream: IO[bytes], digest: hashlib._Hash) -> None:
    """Hash the first bytes of the output and drain the rest, so the command never waits on a full pipe."""
    seen = 0
    with stream:
        while chunk := stream.read1(65_536):  # read() would wait for a full block
            if seen < MAX_CHECK_OUTPUT_BYTES:
                take = chunk[: MAX_CHECK_OUTPUT_BYTES - seen]
                digest.update(take)
                seen += len(take)


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """Stop the command and its process group, such as the test runner behind `npm test`.

    A child that starts its own group, such as `timeout` inside a script, can outlive it.
    """
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            timeout=10,
            check=False,
        )
        proc.kill()
    else:
        # The command itself may be gone while a detached child still holds the output.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=5)


def run_check_command(
    workspace: Path,
    command: str,
    *,
    timeout_seconds: int = DEFAULT_CHECK_TIMEOUT_SECONDS,
) -> CheckOutcome:
    """Execute one optional check command with shell=False, stripped secret env, and bounded hashing."""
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

    started = time.monotonic()
    deadline = started + timeout_seconds
    digest = hashlib.sha256()
    try:
        proc = subprocess.Popen(
            argv,
            cwd=workspace,
            env=_sanitized_check_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            start_new_session=True,
        )
        assert proc.stdout is not None
        # Reading blocks while the command is quiet, so a thread reads and this one keeps the deadline.
        reader = threading.Thread(target=_hash_output, args=(proc.stdout, digest), daemon=True)
        reader.start()
        try:
            exit_code = proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            reader.join(1)
            raise
        # A process that the command left running, such as a test server, can still hold the output.
        remaining = deadline - time.monotonic()
        reader.join(max(1, min(CHECK_OUTPUT_GRACE_SECONDS, remaining)))
        if reader.is_alive():
            _kill_process_tree(proc)
            reader.join(1)
    except FileNotFoundError:
        exit_code = 127
        digest.update(f"Executable not found: {argv[0]}".encode())
    except OSError:
        exit_code = 126  # as in a shell: the file is there, but it cannot run
        digest.update(f"Could not be started: {argv[0]}".encode())
    except subprocess.TimeoutExpired:
        exit_code = 124
        digest.update(f"Command timed out after {timeout_seconds}s.".encode())

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return CheckOutcome(
        command=stripped,
        exit_code=exit_code,
        duration_ms=elapsed_ms,
        stdout_sha256=digest.hexdigest(),
    )
