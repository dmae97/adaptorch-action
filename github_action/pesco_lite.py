"""Zero-API-Key local PESCO-LITE structural PR advisor (stdlib only).

Implements transparent, deterministic structural heuristics over generic git diff
metadata and optional local check-command outcomes. Contains zero proprietary
AdaptOrch engine algorithms, learned weights, or server-side verdict logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from git_diff import CheckOutcome, GitDiffBundle

TOPOLOGY_SINGLE_PASS = "SINGLE_PASS"
TOPOLOGY_SEQUENTIAL_CHECKLIST = "SEQUENTIAL_CHECKLIST"
TOPOLOGY_PARALLEL_MODULE_SPLIT = "PARALLEL_MODULE_SPLIT"
TOPOLOGY_ESCALATE_GUARD = "ESCALATE_GUARD"

RISK_LOW = "LOW"
RISK_MEDIUM = "MEDIUM"
RISK_HIGH = "HIGH"
RISK_BLOCKED = "BLOCKED"

SIZE_ORDER: dict[str, int] = {"XS": 1, "S": 2, "M": 3, "L": 4, "XL": 5}
ALLOWED_MAX_PR_SIZES = {"off", "L", "XL"}


@dataclass(frozen=True, slots=True)
class PescoLiteCheck:
    """One ordered structural guard check in the local PESCO-LITE trace."""

    name: str
    status: str  # PASS | WARN | FAIL | SKIP
    detail: str


@dataclass(frozen=True, slots=True)
class PescoLiteAdvice:
    """Deterministic local PESCO-LITE review topology and risk advice."""

    mode: str
    topology: str
    risk: str
    modules_touched: tuple[str, ...]
    checks: tuple[PescoLiteCheck, ...]
    reason: str
    size_exceeded: bool

    def checks_summary(self) -> str:
        return ",".join(f"{item.name}={item.status}" for item in self.checks)


def _top_level_module(rel_path: str) -> str:
    parts = Path(rel_path).parts
    if len(parts) <= 1:
        return "(root)"
    if parts[0] in {"src", "packages", "apps", "lib", "services"} and len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def _extract_modules(bundle: GitDiffBundle) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for item in bundle.top_files:
        seen[_top_level_module(item.path)] = None
    for line in bundle.stat_text.splitlines():
        if not line.startswith("- ") or line.startswith("- ..."):
            continue
        path_part = line[2:].split(" (+", 1)[0].strip()
        if path_part:
            seen[_top_level_module(path_part)] = None
    return tuple(sorted(seen.keys()))


def evaluate_pesco_lite(
    bundle: GitDiffBundle,
    *,
    check_outcome: CheckOutcome | None = None,
    fail_on_secrets: bool = True,
    max_pr_size: str = "off",
) -> PescoLiteAdvice:
    """Evaluate open structural PR signals and emit local PESCO-LITE review advice."""
    normalized_cap = (max_pr_size or "off").strip()
    if normalized_cap.lower() == "off":
        normalized_cap = "off"
    else:
        normalized_cap = normalized_cap.upper()
    if normalized_cap not in ALLOWED_MAX_PR_SIZES:
        raise ValueError("max-pr-size must be off, L, or XL.")

    modules = _extract_modules(bundle)
    module_count = len(modules)
    secret_count = len(bundle.secret_alerts)
    zero_test_source_edit = bundle.source_files > 0 and bundle.test_files == 0
    check_failed = check_outcome is not None and check_outcome.exit_code != 0

    size_rank = SIZE_ORDER.get(bundle.size_label, 5)
    size_exceeded = normalized_cap != "off" and size_rank >= SIZE_ORDER[normalized_cap]

    checks: list[PescoLiteCheck] = []

    if secret_count > 0:
        checks.append(
            PescoLiteCheck(
                name="secret-hygiene",
                status="FAIL" if fail_on_secrets else "WARN",
                detail=f"{secret_count} potential secret or sensitive-file alert(s)",
            )
        )
    else:
        checks.append(
            PescoLiteCheck(
                name="secret-hygiene",
                status="PASS",
                detail="0 credential patterns or sensitive files detected",
            )
        )

    if size_exceeded:
        checks.append(
            PescoLiteCheck(
                name="diff-scope",
                status="FAIL",
                detail=f"PR size {bundle.size_label} meets/exceeds max-pr-size={normalized_cap}",
            )
        )
    elif bundle.size_label in {"L", "XL"}:
        checks.append(
            PescoLiteCheck(
                name="diff-scope",
                status="WARN",
                detail=(
                    f"Large PR ({bundle.size_label}: "
                    f"+{bundle.additions}/-{bundle.deletions} lines)"
                ),
            )
        )
    else:
        checks.append(
            PescoLiteCheck(
                name="diff-scope",
                status="PASS",
                detail=f"Bounded PR ({bundle.size_label}: +{bundle.additions}/-{bundle.deletions})",
            )
        )

    if bundle.source_files == 0:
        checks.append(
            PescoLiteCheck(
                name="test-coverage-touch",
                status="SKIP",
                detail="No non-test source files modified",
            )
        )
    elif zero_test_source_edit:
        checks.append(
            PescoLiteCheck(
                name="test-coverage-touch",
                status="WARN",
                detail=f"{bundle.source_files} source file(s) changed with 0 test files touched",
            )
        )
    else:
        checks.append(
            PescoLiteCheck(
                name="test-coverage-touch",
                status="PASS",
                detail=(
                    f"{bundle.test_files} test file(s) updated alongside "
                    f"{bundle.source_files} source file(s)"
                ),
            )
        )

    if module_count >= 3:
        checks.append(
            PescoLiteCheck(
                name="module-blast-radius",
                status="WARN",
                detail=f"{module_count} distinct top-level modules touched",
            )
        )
    else:
        checks.append(
            PescoLiteCheck(
                name="module-blast-radius",
                status="PASS",
                detail=f"{module_count} top-level module(s) touched",
            )
        )

    if check_outcome is None:
        checks.append(
            PescoLiteCheck(
                name="local-check-command",
                status="SKIP",
                detail="No check-command configured",
            )
        )
    elif check_failed:
        checks.append(
            PescoLiteCheck(
                name="local-check-command",
                status="FAIL",
                detail=f"Exited with code {check_outcome.exit_code} ({check_outcome.duration_ms}ms)",
            )
        )
    else:
        checks.append(
            PescoLiteCheck(
                name="local-check-command",
                status="PASS",
                detail=f"Exited 0 ({check_outcome.duration_ms}ms)",
            )
        )

    hard_blocked = (fail_on_secrets and secret_count > 0) or check_failed or size_exceeded

    if hard_blocked:
        topology = TOPOLOGY_ESCALATE_GUARD
        risk = RISK_BLOCKED
        if fail_on_secrets and secret_count > 0:
            reason = (
                "Blocked by secret-hygiene guard; remove credentials or sensitive files "
                "before reviewing or merging."
            )
        elif check_failed and check_outcome is not None:
            reason = (
                f"Blocked by local check-command (exit {check_outcome.exit_code}); "
                "fix failing checks before review."
            )
        else:
            reason = (
                f"Blocked by diff-scope cap ({bundle.size_label} >= {normalized_cap}); "
                "split into smaller focused pull requests."
            )
    elif secret_count > 0 or bundle.size_label == "XL":
        topology = TOPOLOGY_ESCALATE_GUARD
        risk = RISK_HIGH
        reason = (
            "High-risk PR scope or secret warning; split the diff and audit sensitive "
            "hunks before approval."
        )
    elif bundle.size_label == "L" or module_count >= 3:
        topology = TOPOLOGY_PARALLEL_MODULE_SPLIT
        risk = RISK_HIGH if zero_test_source_edit else RISK_MEDIUM
        reason = (
            f"Multi-module or large change ({bundle.size_label}, {module_count} module(s)); "
            "review each module boundary in parallel, then verify cross-module integration."
        )
    elif bundle.size_label == "M" or zero_test_source_edit or bundle.changed_files > 3:
        topology = TOPOLOGY_SEQUENTIAL_CHECKLIST
        risk = RISK_MEDIUM
        if zero_test_source_edit:
            reason = (
                "Source changes without test updates; review implementation first, then "
                "require explicit test verification."
            )
        else:
            reason = (
                f"Moderate diff ({bundle.size_label}, {bundle.changed_files} files); "
                "run a sequential code + test checklist review."
            )
    else:
        topology = TOPOLOGY_SINGLE_PASS
        risk = RISK_LOW
        reason = (
            f"Focused PR ({bundle.size_label}, {bundle.changed_files} file(s), "
            f"{module_count} module(s)); single-pass review is sufficient."
        )

    return PescoLiteAdvice(
        mode="local-lite",
        topology=topology,
        risk=risk,
        modules_touched=modules,
        checks=tuple(checks),
        reason=reason,
        size_exceeded=size_exceeded,
    )
