"""Zero-dependency SARIF 2.1.0 emitter for GitHub Code Scanning (stdlib only).

Emits location-only security and structural PR findings with zero raw secret
values and zero proprietary AdaptOrch scoring logic.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path

from git_diff import GitDiffBundle
from pesco_lite import PescoLiteAdvice
from test_gate import Edit

SARIF_SCHEMA = (
    "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/sarif-2.1/schema/sarif-schema-2.1.0.json"
)

_RULES: tuple[dict[str, object], ...] = (
    {
        "id": "adaptorch/secret-alert",
        "name": "PotentialSecretOrSensitiveFile",
        "shortDescription": {"text": "Potential credential pattern or sensitive file modified in PR diff."},
        "defaultConfiguration": {"level": "error"},
        "properties": {"tags": ["security", "secrets", "adaptorch"]},
    },
    {
        "id": "adaptorch/ci-workflow-touch",
        "name": "CiWorkflowModified",
        "shortDescription": {"text": "GitHub Actions workflow or CI definition modified; review permissions and pinned SHAs."},
        "defaultConfiguration": {"level": "warning"},
        "properties": {"tags": ["security", "ci-cd", "supply-chain", "adaptorch"]},
    },
    {
        "id": "adaptorch/ci-supply-chain-hazard",
        "name": "CiSupplyChainHazard",
        "shortDescription": {"text": "Risky workflow trigger, permission, unpinned ref, or script injection pattern detected."},
        "defaultConfiguration": {"level": "warning"},
        "properties": {"tags": ["security", "ci-cd", "supply-chain", "adaptorch"]},
    },
    {
        "id": "adaptorch/zero-test-source-edit",
        "name": "ZeroTestSourceEdit",
        "shortDescription": {"text": "Source code changed with zero test files updated in this pull request."},
        "defaultConfiguration": {"level": "note"},
        "properties": {"tags": ["maintainability", "testing", "adaptorch"]},
    },
    {
        "id": "adaptorch/test-net-deletion",
        "name": "TestNetDeletion",
        "shortDescription": {"text": "Net test lines deleted alongside source changes; verify assertions were not weakened."},
        "defaultConfiguration": {"level": "warning"},
        "properties": {"tags": ["maintainability", "testing", "adaptorch"]},
    },
    {
        "id": "adaptorch/base-test-changed",
        "name": "BaseTestChanged",
        "shortDescription": {"text": "A test of the base fails on the new code and was rewritten, skipped, removed or left out."},
        "defaultConfiguration": {"level": "warning"},
        "properties": {"tags": ["maintainability", "testing", "adaptorch"]},
    },
    {
        "id": "adaptorch/diff-integrity",
        "name": "DiffIntegrityNotice",
        "shortDescription": {"text": "Shallow git clone, raw diff truncation, or capped alert list limited scanning visibility."},
        "defaultConfiguration": {"level": "warning"},
        "properties": {"tags": ["ci-cd", "reliability", "adaptorch"]},
    },
)


def _fingerprint(rule_id: str, uri: str, line: int, subrule: str = "") -> dict[str, str]:
    raw = f"{rule_id}|{uri}|{max(1, int(line))}|{subrule}".encode("utf-8")
    return {"primaryLocationLineHash": hashlib.sha256(raw).hexdigest()[:32]}


def _location(uri: str, line: int = 1) -> list[dict[str, object]]:
    return [
        {
            "physicalLocation": {
                "artifactLocation": {"uri": uri},
                "region": {"startLine": max(1, int(line))},
            }
        }
    ]


def build_sarif_log(
    bundle: GitDiffBundle,
    advice: PescoLiteAdvice,
    *,
    fail_on_secrets: bool = True,
    test_edits: Sequence[Edit] = (),
) -> dict[str, object]:
    """Construct a schema-valid SARIF 2.1.0 log containing zero raw secrets."""
    results: list[dict[str, object]] = []
    secret_level = "error" if fail_on_secrets else "warning"
    for alert in bundle.secret_alerts:
        results.append({
            "ruleId": "adaptorch/secret-alert",
            "level": secret_level,
            "message": {
                "text": (
                    f"Potential credential or sensitive file change detected by rule '{alert.rule}'. "
                    "Secret values are never emitted."
                )
            },
            "locations": _location(alert.file, alert.line),
            "partialFingerprints": _fingerprint(
                "adaptorch/secret-alert", alert.file, alert.line, alert.rule
            ),
        })

    for ci_path in bundle.ci_paths:
        results.append({
            "ruleId": "adaptorch/ci-workflow-touch",
            "level": "warning",
            "message": {
                "text": (
                    f"CI/workflow file '{ci_path}' was modified; audit permissions, "
                    "third-party action SHA pinning, and token exposure."
                )
            },
            "locations": _location(ci_path, 1),
            "partialFingerprints": _fingerprint("adaptorch/ci-workflow-touch", ci_path, 1),
        })

    for hazard in bundle.ci_hazards:
        results.append({
            "ruleId": "adaptorch/ci-supply-chain-hazard",
            "level": "warning",
            "message": {
                "text": (
                    f"CI supply-chain hazard detected by rule '{hazard.rule}' in '{hazard.file}'. "
                    "Raw workflow line content is never emitted."
                )
            },
            "locations": _location(hazard.file, hazard.line),
            "partialFingerprints": _fingerprint(
                "adaptorch/ci-supply-chain-hazard", hazard.file, hazard.line, hazard.rule
            ),
        })

    if bundle.source_files > 0 and bundle.test_files == 0:
        first_src = next(
            (item.path for item in (bundle.all_files or bundle.top_files) if item.role == "source"),
            None,
        )
        if first_src:
            results.append({
                "ruleId": "adaptorch/zero-test-source-edit",
                "level": "note",
                "message": {
                    "text": (
                        f"{bundle.source_files} source file(s) changed with 0 test files updated "
                        f"(PESCO-LITE topology: {advice.topology}, risk: {advice.risk})."
                    )
                },
                "locations": _location(first_src, 1),
                "partialFingerprints": _fingerprint("adaptorch/zero-test-source-edit", first_src, 1),
            })

    if bundle.test_net_deletions > 0:
        first_test = next(
            (
                item.path
                for item in (bundle.all_files or bundle.top_files)
                if item.role == "test" or item.is_test
            ),
            None,
        )
        if first_test:
            results.append({
                "ruleId": "adaptorch/test-net-deletion",
                "level": "warning",
                "message": {
                    "text": (
                        f"Net -{bundle.test_net_deletions} test line(s) removed alongside "
                        f"{bundle.source_files} source file(s)."
                    )
                },
                "locations": _location(first_test, 1),
                "partialFingerprints": _fingerprint("adaptorch/test-net-deletion", first_test, 1),
            })

    for edit in test_edits:
        if edit.path:
            what = edit.what.partition(" ")[0]
            line = 1 if what == "removed" else edit.line
            results.append({
                "ruleId": "adaptorch/base-test-changed",
                "level": "warning",
                "message": {
                    "text": f"{edit.title()}. It does not pass on the new code as the base has it, so check the edit."
                },
                "locations": _location(edit.path, line),
                "partialFingerprints": _fingerprint("adaptorch/base-test-changed", edit.path, line, edit.test),
            })

    secret_truncated = bundle.total_secret_alerts > len(bundle.secret_alerts)
    ci_hazards_truncated = bundle.total_ci_hazards > len(bundle.ci_hazards)
    if bundle.shallow_clone or bundle.raw_truncated or secret_truncated or ci_hazards_truncated:
        details: list[str] = []
        if bundle.shallow_clone:
            details.append("shallow clone detected (configure actions/checkout with fetch-depth: 0)")
        if bundle.raw_truncated:
            details.append("raw diff exceeded 4 MiB scan cap")
        if secret_truncated:
            details.append(
                f"secret alert list capped at 25; total {bundle.total_secret_alerts} alert(s)"
            )
        if ci_hazards_truncated:
            details.append(
                f"CI hazard list capped at 25; total {bundle.total_ci_hazards} hazard(s)"
            )
        results.append({
            "ruleId": "adaptorch/diff-integrity",
            "level": "warning",
            "message": {"text": "Diff scan integrity notice: " + "; ".join(details) + "."},
            "locations": _location(".github/workflows", 1),
            "partialFingerprints": _fingerprint("adaptorch/diff-integrity", ".github/workflows", 1),
        })

    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "AdaptOrch PESCO-LITE PR Guard",
                        "informationUri": "https://github.com/dmae97/adaptorch-action",
                        "rules": list(_RULES),
                    }
                },
                "automationDetails": {
                    "id": f"adaptorch-pesco-lite/{bundle.head_sha[:12]}",
                },
                "results": results,
            }
        ],
    }


def write_sarif_file(
    path: Path,
    bundle: GitDiffBundle,
    advice: PescoLiteAdvice,
    *,
    fail_on_secrets: bool = True,
    test_edits: Sequence[Edit] = (),
) -> str:
    """Write canonical SARIF 2.1.0 JSON to *path* and return its SHA-256 hex digest."""
    payload = build_sarif_log(bundle, advice, fail_on_secrets=fail_on_secrets, test_edits=test_edits)
    raw = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("xb") as fh:
        fh.write(raw)
    return hashlib.sha256(raw).hexdigest()
