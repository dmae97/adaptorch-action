"""Zero-API-Key local PESCO-LITE structural PR advisor (stdlib only).

Implements transparent, deterministic structural heuristics over generic git diff
metadata and optional local check-command outcomes. Contains zero proprietary
AdaptOrch engine algorithms, learned weights, or server-side verdict logic.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from git_diff import CheckOutcome, GitDiffBundle
from review_graph import ModuleGraph, build_module_graph, extract_modules, top_level_module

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
    module_graph: ModuleGraph | None = None
    ci_hazards_count: int = 0

    def checks_summary(self) -> str:
        return ",".join(f"{item.name}={item.status}" for item in self.checks)

    def to_plan_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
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
            "ci_hazards_count": self.ci_hazards_count,
        }
        if self.module_graph is not None:
            payload["module_graph"] = self.module_graph.to_payload()
        return payload


def with_test_gate(
    advice: PescoLiteAdvice, verdict: str, reasons: tuple[str, ...], *, blocked: bool
) -> PescoLiteAdvice:
    """Add the test gate as the last check. A change the gate questions is never LOW risk."""
    status = "PASS" if verdict == "PASS" else ("FAIL" if blocked or verdict == "FAIL" else "WARN")
    detail = verdict + (f" ({', '.join(reasons)})" if reasons else "")
    checks = (*advice.checks, PescoLiteCheck(name="test-gate", status=status, detail=detail))
    if verdict == "PASS" or advice.risk == RISK_BLOCKED:
        return replace(advice, checks=checks)
    if blocked:
        return replace(
            advice,
            checks=checks,
            topology=TOPOLOGY_ESCALATE_GUARD,
            risk=RISK_BLOCKED,
            reason=f"Blocked by test-gate ({detail}); read which tests changed before merge.",
        )
    floor = RISK_MEDIUM if verdict == "REVIEW" else RISK_HIGH
    order = (RISK_LOW, RISK_MEDIUM, RISK_HIGH, RISK_BLOCKED)
    sequential = advice.topology == TOPOLOGY_SINGLE_PASS
    return replace(
        advice,
        checks=checks,
        topology=TOPOLOGY_SEQUENTIAL_CHECKLIST if sequential else advice.topology,
        risk=max(advice.risk, floor, key=order.index),
        reason=f"The test gate says {detail}. Read the tests of this change first.",
    )


def _top_level_module(rel_path: str) -> str:
    return top_level_module(rel_path)


def _extract_modules(bundle: GitDiffBundle) -> tuple[str, ...]:
    return extract_modules(bundle)


def _build_review_stages(
    topology: str,
    modules: tuple[str, ...],
    bundle: GitDiffBundle,
    module_graph: ModuleGraph | None = None,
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
        if module_graph is not None and module_graph.waves:
            stages: list[dict[str, object]] = []
            for idx, wave in enumerate(module_graph.waves, start=1):
                stages.append(
                    {
                        "stage": idx,
                        "mode": "parallel_module_review" if len(wave) > 1 else "module_review",
                        "targets": list(wave),
                    }
                )
            stages.append(
                {
                    "stage": len(stages) + 1,
                    "mode": "integration_and_test_check",
                    "focus": "Verify cross-module contracts and regression tests",
                }
            )
            return tuple(stages)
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
        if module_graph is not None and module_graph.cycles:
            return (
                {
                    "stage": 1,
                    "mode": "cycle_resolution_review",
                    "targets": [m for comp in module_graph.cycles for m in comp],
                    "focus": "Review circular module dependencies together before checking callers",
                },
                {
                    "stage": 2,
                    "mode": "verification_checklist",
                    "focus": "Confirm CI workflows, supply-chain hazards, and test pass",
                },
            )
        if module_graph is not None and module_graph.waves and len(module_graph.waves) >= 3:
            stages = [
                {
                    "stage": idx,
                    "mode": "dependency_wave_review",
                    "targets": list(wave),
                }
                for idx, wave in enumerate(module_graph.waves, start=1)
            ]
            stages.append(
                {
                    "stage": len(stages) + 1,
                    "mode": "verification_checklist",
                    "focus": "Confirm cross-module contracts, CI workflows, and test pass",
                }
            )
            return tuple(stages)
        focus = (
            "Review source changes, then verify missing test coverage"
            if bundle.source_files > 0 and bundle.test_files == 0
            else (
                "Review source changes and deleted test lines before approval"
                if bundle.test_net_deletions > 0
                else "Review implementation and corresponding tests sequentially"
            )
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
    workspace: Path | None = None,
) -> PescoLiteAdvice:
    """Evaluate open structural PR signals and emit local PESCO-LITE review advice."""
    normalized_cap = (max_pr_size or "off").strip()
    if normalized_cap.lower() == "off":
        normalized_cap = "off"
    else:
        normalized_cap = normalized_cap.upper()
    if normalized_cap not in ALLOWED_MAX_PR_SIZES:
        raise ValueError("max-pr-size must be off, S, M, L, or XL.")

    module_graph = build_module_graph(bundle, workspace=workspace)
    modules = module_graph.modules
    module_count = len(modules)
    secret_count = max(len(bundle.secret_alerts), bundle.total_secret_alerts)
    ci_hazards_count = max(len(bundle.ci_hazards), bundle.total_ci_hazards)
    secret_truncated = secret_count > len(bundle.secret_alerts)
    ci_hazards_truncated = ci_hazards_count > len(bundle.ci_hazards)
    zero_test_source_edit = bundle.source_files > 0 and bundle.test_files == 0
    zero_test_blocked = fail_on_zero_tests and zero_test_source_edit
    check_failed = check_outcome is not None and check_outcome.exit_code != 0
    coupled_chain = (
        module_count >= 3
        and module_graph.coupling_density >= 0.5
        and len(module_graph.waves) >= 3
    )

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
        ci_detail = f"{bundle.ci_files} CI/workflow or action definition file(s) modified"
        if ci_hazards_count > 0:
            ci_detail += f"; {ci_hazards_count} supply-chain hazard(s)"
        checks.append(
            PescoLiteCheck(
                name="ci-workflow-touch",
                status="WARN",
                detail=ci_detail,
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

    if module_graph.cycles:
        cycle_count = sum(len(c) for c in module_graph.cycles)
        checks.append(
            PescoLiteCheck(
                name="module-blast-radius",
                status="WARN",
                detail=(
                    f"{module_count} code module(s) touched with circular dependency across "
                    f"{cycle_count} module(s)"
                ),
            )
        )
    elif module_count >= 3:
        blast_detail = f"{module_count} distinct code modules touched"
        if module_graph.edges:
            blast_detail += (
                f" (coupling={module_graph.coupling_density:.2f}, "
                f"waves={len(module_graph.waves)})"
            )
        checks.append(
            PescoLiteCheck(
                name="module-blast-radius",
                status="WARN",
                detail=blast_detail,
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
    if secret_truncated:
        notes.append(f"secret alert list capped at 25; total {secret_count}")
    if ci_hazards_truncated:
        notes.append(f"CI hazard list capped at 25; total {ci_hazards_count}")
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
    elif module_graph.cycles:
        topology = TOPOLOGY_SEQUENTIAL_CHECKLIST
        risk = RISK_HIGH
        reason = (
            "Circular dependency detected across modified modules; review the coupled cycle "
            "together sequentially instead of splitting in parallel."
        )
    elif coupled_chain:
        topology = TOPOLOGY_SEQUENTIAL_CHECKLIST
        risk = (
            RISK_HIGH
            if (
                zero_test_source_edit
                or bundle.test_net_deletions > 0
                or bundle.ci_files > 0
                or ci_hazards_count > 0
            )
            else RISK_MEDIUM
        )
        reason = (
            f"Strongly coupled multi-module chain ({module_count} modules, "
            f"coupling={module_graph.coupling_density:.2f}, {len(module_graph.waves)} waves); "
            "review dependency waves sequentially from leaf dependencies outward."
        )
    elif bundle.size_label == "L" or module_count >= 3:
        topology = TOPOLOGY_PARALLEL_MODULE_SPLIT
        risk = (
            RISK_HIGH
            if (
                zero_test_source_edit
                or bundle.test_net_deletions > 0
                or bundle.ci_files > 0
                or ci_hazards_count > 0
            )
            else RISK_MEDIUM
        )
        reason = (
            f"Multi-module or large change ({bundle.size_label}, {module_count} module(s)); "
            "review each module boundary in parallel, then verify cross-module integration."
        )
    elif (
        bundle.size_label == "M"
        or zero_test_source_edit
        or bundle.test_net_deletions > 0
        or bundle.ci_files > 0
        or ci_hazards_count > 0
        or bundle.shallow_clone
        or bundle.raw_truncated
        or bundle.changed_files > 3
    ):
        topology = TOPOLOGY_SEQUENTIAL_CHECKLIST
        risk = RISK_HIGH if ci_hazards_count > 0 else RISK_MEDIUM
        if ci_hazards_count > 0:
            reason = (
                f"{ci_hazards_count} CI supply-chain hazard(s) detected; audit triggers, "
                "permissions, pinned SHAs, and expression handling before approval."
            )
        elif bundle.ci_files > 0:
            reason = (
                "CI/workflow files modified; review permissions, pinned action SHAs, "
                "and token exposure before approval."
            )
        elif zero_test_source_edit:
            reason = (
                "Source changes without test updates; review implementation first, then "
                "require explicit test verification."
            )
        elif bundle.test_net_deletions > 0:
            reason = (
                f"Net -{bundle.test_net_deletions} test line(s) deleted alongside source changes; "
                "verify test assertions were not weakened."
            )
        elif bundle.shallow_clone or bundle.raw_truncated:
            reason = (
                "Incomplete diff visibility (shallow clone or truncated raw diff); "
                "review full base-to-HEAD diff with fetch-depth: 0."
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

    stages = _build_review_stages(topology, modules, bundle, module_graph=module_graph)
    return PescoLiteAdvice(
        mode="local-lite",
        topology=topology,
        risk=risk,
        modules_touched=modules,
        checks=tuple(checks),
        reason=reason,
        size_exceeded=size_exceeded,
        review_stages=stages,
        module_graph=module_graph,
        ci_hazards_count=ci_hazards_count,
    )
