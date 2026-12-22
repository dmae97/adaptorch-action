"""Zero-API-Key local PESCO-LITE structural PR advisor (stdlib only).

Implements transparent, deterministic structural heuristics over generic git diff
metadata and optional local check-command outcomes. Contains zero proprietary
AdaptOrch engine algorithms, learned weights, or server-side verdict logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from git_diff import CheckOutcome, FileStat, GitDiffBundle

TOPOLOGY_SINGLE_PASS = "SINGLE_PASS"
TOPOLOGY_SEQUENTIAL_CHECKLIST = "SEQUENTIAL_CHECKLIST"
TOPOLOGY_PARALLEL_MODULE_SPLIT = "PARALLEL_MODULE_SPLIT"
TOPOLOGY_ESCALATE_GUARD = "ESCALATE_GUARD"

RISK_LOW = "LOW"
RISK_MEDIUM = "MEDIUM"
RISK_HIGH = "HIGH"
RISK_BLOCKED = "BLOCKED"

SIZE_ORDER: dict[str, int] = {"XS": 1, "S": 2, "M": 3, "L": 4, "XL": 5}
ALLOWED_MAX_PR_SIZES = {"off", "S", "M", "L", "XL"}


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
    review_stages: tuple[dict[str, object], ...] = ()

    def checks_summary(self) -> str:
        return ",".join(f"{item.name}={item.status}" for item in self.checks)

    def to_plan_payload(self) -> dict[str, object]:
        return {
            "schema_version": "adaptorch.pesco-lite-plan/v1",
            "mode": self.mode,
            "zero_byok": True,
            "is_correctness_proof": False,
            "topology": self.topology,
            "risk": self.risk,
            "modules_touched": list(self.modules_touched),
            "review_stages": list(self.review_stages),
            "checks": [
                {"name": item.name, "status": item.status, "detail": item.detail}
                for item in self.checks
            ],
            "reason": self.reason,
        }


def _top_level_module(rel_path: str) -> str:
    parts = Path(rel_path).parts
    if len(parts) <= 1:
        return "(root)"
    if parts[0] in {"src", "packages", "apps", "lib", "services"} and len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def _is_blast_radius_item(item: FileStat) -> bool:
    if item.is_test or item.role in {"test", "docs"}:
        return False
    return _top_level_module(item.path) != "(root)"


def _extract_modules(bundle: GitDiffBundle) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    items = bundle.all_files if bundle.all_files else bundle.top_files
    if items:
        for item in items:
            if _is_blast_radius_item(item):
                seen[_top_level_module(item.path)] = None
        if seen:
            return tuple(sorted(seen.keys()))
        # If every touched file is root-level or test/docs, fall back to non-test/non-doc paths
        for item in items:
            if not item.is_test and item.role != "docs":
                seen[_top_level_module(item.path)] = None
        return tuple(sorted(seen.keys()))

    for line in bundle.stat_text.splitlines():
        if not line.startswith("- ") or line.startswith("- ..."):
            continue
        path_part = line[2:].rsplit(" (+", 1)[0].strip()
        if path_part:
            seen[_top_level_module(path_part)] = None
    return tuple(sorted(seen.keys()))


def _build_review_stages(
    topology: str,
    modules: tuple[str, ...],
    bundle: GitDiffBundle,
) -> tuple[dict[str, object], ...]:
    if topology == TOPOLOGY_ESCALATE_GUARD:
        return (
            {
                "stage": 1,
                "mode": "blocking_triage",
                "focus": "Resolve secret alerts, failing checks, or oversized diff before code review",
            },
            {
                "stage": 2,
                "mode": "split_or_reverify",
                "focus": "Re-run keyless PESCO-LITE and local checks after remediation",
            },
        )
    if topology == TOPOLOGY_PARALLEL_MODULE_SPLIT:
        return (
            {
                "stage": 1,
                "mode": "parallel_module_review",
                "targets": list(modules) if modules else ["changed_modules"],
            },
            {
                "stage": 2,
                "mode": "integration_and_test_check",
                "focus": "Verify cross-module contracts and regression tests",
            },
        )
    if topology == TOPOLOGY_SEQUENTIAL_CHECKLIST:
        focus = (
            "Review source changes, then verify missing test coverage"
            if bundle.source_files > 0 and bundle.test_files == 0
            else "Review implementation and corresponding tests sequentially"
        )
        return (
            {"stage": 1, "mode": "implementation_review", "focus": focus},
            {"stage": 2, "mode": "verification_checklist", "focus": "Confirm CI workflows and test pass"},
        )
    return (
        {
            "stage": 1,
            "mode": "single_pass",
            "focus": "Focused single-pass review over bounded diff",
        },
    )


def evaluate_pesco_lite(
    bundle: GitDiffBundle,
    *,
    check_outcome: CheckOutcome | None = None,
    fail_on_secrets: bool = True,
    max_pr_size: str = "off",
    fail_on_zero_tests: bool = False,
) -> PescoLiteAdvice:
    """Evaluate open structural PR signals and emit local PESCO-LITE review advice."""
    normalized_cap = (max_pr_size or "off").strip()
    if normalized_cap.lower() == "off":
        normalized_cap = "off"
    else:
        normalized_cap = normalized_cap.upper()
    if normalized_cap not in ALLOWED_MAX_PR_SIZES:
        raise ValueError("max-pr-size must be off, S, M, L, or XL.")

    modules = _extract_modules(bundle)
    module_count = len(modules)
    secret_count = max(len(bundle.secret_alerts), bundle.total_secret_alerts)
    zero_test_source_edit = bundle.source_files > 0 and bundle.test_files == 0
    zero_test_blocked = fail_on_zero_tests and zero_test_source_edit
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
                status="FAIL" if zero_test_blocked else "WARN",
                detail=f"{bundle.source_files} source file(s) changed with 0 test files touched",
            )
        )
    elif bundle.test_net_deletions > 0:
        checks.append(
            PescoLiteCheck(
                name="test-coverage-touch",
                status="WARN",
                detail=(
                    f"{bundle.test_files} test file(s) touched but net -{bundle.test_net_deletions} "
                    f"test line(s) removed alongside {bundle.source_files} source file(s)"
                ),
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

    if bundle.ci_files > 0:
        checks.append(
            PescoLiteCheck(
                name="ci-workflow-touch",
                status="WARN",
                detail=f"{bundle.ci_files} CI/workflow or action definition file(s) modified",
            )
        )
    else:
        checks.append(
            PescoLiteCheck(
                name="ci-workflow-touch",
                status="PASS",
                detail="0 CI workflow files modified",
            )
        )

    if module_count >= 3:
        checks.append(
            PescoLiteCheck(
                name="module-blast-radius",
                status="WARN",
                detail=f"{module_count} distinct code modules touched",
            )
        )
    else:
        checks.append(
            PescoLiteCheck(
                name="module-blast-radius",
                status="PASS",
                detail=f"{module_count} code module(s) touched",
            )
        )

    notes: list[str] = []
    if bundle.shallow_clone:
        notes.append("shallow clone (use actions/checkout fetch-depth: 0)")
    if bundle.raw_truncated:
        notes.append("raw diff exceeded 4 MiB scan cap (file list still checked via numstat)")
    incomplete = bool(notes)
    if bundle.paths_limited:
        notes.append(f"only the paths in diff-paths scanned ({bundle.changed_files} changed file(s))")
    if bundle.base_ref == "HEAD~1":
        notes.append("only the changes since HEAD~1 scanned")
    if not notes:
        notes.append("full base-to-HEAD diff scanned")
    if bundle.binary_files:
        notes.append(f"{bundle.binary_files} binary file(s) not read")
    detail = "; ".join(notes)
    checks.append(
        PescoLiteCheck(
            name="diff-integrity",
            status="WARN" if incomplete else "PASS",
            detail=detail if incomplete else detail[0].upper() + detail[1:],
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

    blockers: list[str] = []
    if fail_on_secrets and secret_count > 0:
        blockers.append(f"secret-hygiene ({secret_count} alert(s))")
    if check_failed and check_outcome is not None:
        blockers.append(f"local-check-command (exit {check_outcome.exit_code})")
    if size_exceeded:
        blockers.append(f"diff-scope ({bundle.size_label} >= {normalized_cap})")
    if zero_test_blocked:
        blockers.append("test-coverage-touch (0 test files updated)")

    if blockers:
        topology = TOPOLOGY_ESCALATE_GUARD
        risk = RISK_BLOCKED
        reason = f"Blocked by {', '.join(blockers)}; resolve blocking guard findings before merge."
    elif secret_count > 0 or bundle.size_label == "XL":
        topology = TOPOLOGY_ESCALATE_GUARD
        risk = RISK_HIGH
        reason = (
            "High-risk PR scope or secret warning; split the diff and audit sensitive "
            "hunks before approval."
        )
    elif bundle.size_label == "L" or module_count >= 3:
        topology = TOPOLOGY_PARALLEL_MODULE_SPLIT
        risk = RISK_HIGH if (zero_test_source_edit or bundle.ci_files > 0) else RISK_MEDIUM
        reason = (
            f"Multi-module or large change ({bundle.size_label}, {module_count} module(s)); "
            "review each module boundary in parallel, then verify cross-module integration."
        )
    elif (
        bundle.size_label == "M"
        or zero_test_source_edit
        or bundle.ci_files > 0
        or bundle.changed_files > 3
    ):
        topology = TOPOLOGY_SEQUENTIAL_CHECKLIST
        risk = RISK_MEDIUM
        if bundle.ci_files > 0:
            reason = (
                "CI/workflow files modified; review permissions, pinned action SHAs, "
                "and token exposure before approval."
            )
        elif zero_test_source_edit:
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
        warned = ", ".join(check.name for check in checks if check.status == "WARN")
        reason = (
            f"Focused PR ({bundle.size_label}, {bundle.changed_files} file(s), "
            f"{module_count} module(s)); "
            + (f"review in one pass and start with {warned}." if warned else "single-pass review is sufficient.")
        )

    stages = _build_review_stages(topology, modules, bundle)
    return PescoLiteAdvice(
        mode="local-lite",
        topology=topology,
        risk=risk,
        modules_touched=modules,
        checks=tuple(checks),
        reason=reason,
        size_exceeded=size_exceeded,
        review_stages=stages,
    )
