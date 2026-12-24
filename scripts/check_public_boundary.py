"""Fail if the public Action repository leaks proprietary logic, binaries, or secrets."""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = "packages/adaptorch-client/src/adaptorch_client/"
ALLOWED = {
    ".github/workflows/ci.yml",
    ".gitignore",
    "LICENSE",
    "README.md",
    "action.yml",
    "assets/adaptorch-logo.svg",
    "assets/adaptorch-pesco-lite-hero.svg",
    "assets/test-gate-summary.svg",
    "examples/adaptorch-pr-guard.yml",
    "examples/adaptorch-test-gate.yml",
    "github_action/git_diff.py",
    "github_action/main.py",
    "github_action/pesco_lite.py",
    "github_action/pr_comment.py",
    "github_action/receipt.py",
    "github_action/review_graph.py",
    "github_action/sarif.py",
    "github_action/test_gate.py",
    "github_action/tests/mock_server.py",
    "github_action/tests/test_action.py",
    "github_action/tests/test_git_diff_and_pr.py",
    "github_action/tests/test_review_graph_and_upgrades.py",
    "github_action/tests/test_test_gate.py",
    "scripts/check_public_boundary.py",
    *(CLIENT + name for name in (
        "__init__.py", "client.py", "config.py", "errors.py", "json_limits.py",
        "keepalive.py", "models.py", "polling.py", "provider.py", "py.typed",
        "report.py", "responses.py", "transport.py",
    )),
}
ALLOWED_INTERNAL_IMPORTS = {
    "adaptorch_client",
    "git_diff",
    "pesco_lite",
    "pr_comment",
    "receipt",
    "review_graph",
    "sarif",
    "test_gate",
}
FORBIDDEN_SUFFIXES = {".so", ".pyd", ".pyc", ".pyo", ".whl", ".wasm", ".rs", ".dll", ".dylib"}

SECRET_PATTERNS = {
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "provider key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"),
    "github token": re.compile(r"\b(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}\b"),
    "adaptorch key": re.compile(r"\bado_(?:live|prod)_[A-Za-z0-9_-]{20,}\b"),
    "local absolute path": re.compile(r"(?:/home/[A-Za-z0-9_-]+|/mnt/[a-zA-Z]/Users/)"),
}

# Anti-reversing guard: reject proprietary Ring -1 / Ring 0 engine identifiers or
# local verdict/tampering heuristics from ever shipping in the public Action repo.
FORBIDDEN_IP_PATTERNS = {
    "engine internal symbol": re.compile(
        r"\b(?:pareto_raw_weight|cek_secret_margin|pesco_rsi|pesco_scm|aeg_te|vault/|"
        r"evaluate_execution_receipt|attestation_signer|DEFAULT_LOCAL_ATTESTATION_KEY|"
        r"scm_core|scm_pesco|scm_curriculum|scm_meta|scm_verify|scm_causal|scm_experience|"
        r"scm_runtime_bridge|scm\s+agi|classiccore|cc_core|cc_replay|lean4export|"
        r"classicmate[- ]h1|h1-rs|Horn\.lean|ClassicCoreHorn|classiccore_bridge|"
        r"everlink1?|betting_cs|saffron_alpha|conformal_gate|verification_posterior|"
        r"selective_risk|switch_dr|empirical_bernstein|cse_ncmh|vera_engine|"
        r"AdaptOrchSelfInvariants|AdaptOrchActionSelfInvariants)\b",
        re.IGNORECASE,
    ),
    "local tampering heuristic": re.compile(
        r"\b(?:TRIVIAL_ASSERTION_RE|SKIP_ADDED_RE|REAL_ASSERTION_RE|"
        r"TEST_TAMPERING_TRIVIAL_ASSERTION|TEST_TAMPERING_SKIP_ADDED|"
        r"TEST_TAMPERING_ASSERTION_DELETED|scan_unified_diff|local_audit)\b"
    ),
    "zero-byok header emission": re.compile(r'["\']X-Provider-Key["\']'),
}


def inspect_tree(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    found: set[str] = set()
    for directory, subdirectories, filenames in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        for name in list(subdirectories):
            path = directory_path / name
            if path.is_symlink():
                errors.append(f"symlink directory: {path.relative_to(root)}")
                subdirectories.remove(name)
            elif name in {".git", "__pycache__"}:
                subdirectories.remove(name)
        for name in filenames:
            path = directory_path / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                errors.append(f"symlink file: {relative}")
                continue
            if path.suffix.lower() in FORBIDDEN_SUFFIXES:
                errors.append(f"forbidden binary or compiled artifact: {relative}")
                continue
            found.add(relative)
            if relative not in ALLOWED:
                errors.append(f"unreviewed file: {relative}")
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                errors.append(f"unreadable or non-text file: {relative}")
                continue
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(text):
                    errors.append(f"possible {label}: {relative}")
            if relative != "scripts/check_public_boundary.py":
                for label, pattern in FORBIDDEN_IP_PATTERNS.items():
                    if pattern.search(text):
                        errors.append(f"anti-reversing violation ({label}): {relative}")
            if path.suffix != ".py":
                continue
            try:
                tree = ast.parse(text, filename=relative)
            except SyntaxError:
                errors.append(f"invalid Python: {relative}")
                continue
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for module in names:
                    module_root = module.split(".", 1)[0]
                    if (
                        module_root not in ALLOWED_INTERNAL_IMPORTS
                        and module_root not in sys.stdlib_module_names
                    ):
                        errors.append(f"non-client or non-stdlib import: {relative}")
    missing = ALLOWED - found
    errors.extend(f"missing reviewed file: {path}" for path in sorted(missing))
    return sorted(set(errors))


def main() -> int:
    errors = inspect_tree(ROOT)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print(f"Public distribution boundary passed ({len(ALLOWED)} reviewed files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
