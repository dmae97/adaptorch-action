"""Zero-dependency SARIF 2.1.0 emitter for GitHub Code Scanning (stdlib only).

Emits location-only security and structural PR findings with zero raw secret
values and zero proprietary AdaptOrch scoring logic.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from git_diff import GitDiffBundle
from pesco_lite import PescoLiteAdvice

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
        "id": "adaptorch/zero-test-source-edit",
        "name": "ZeroTestSourceEdit",
        "shortDescription": {"text": "Source code changed with zero test files updated in this pull request."},
        "defaultConfiguration": {"level": "note"},
        "properties": {"tags": ["maintainability", "testing", "adaptorch"]},
    },
    {
        "id": "adaptorch/diff-integrity",
        "name": "DiffIntegrityNotice",
        "shortDescription": {"text": "Shallow git clone or raw diff truncation limited line-level hunk scanning."},
        "defaultConfiguration": {"level": "warning"},
        "properties": {"tags": ["ci-cd", "reliability", "adaptorch"]},
    },
)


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
            })

    if bundle.shallow_clone or bundle.raw_truncated:
        details: list[str] = []
        if bundle.shallow_clone:
            details.append("shallow clone detected (configure actions/checkout with fetch-depth: 0)")
        if bundle.raw_truncated:
            details.append("raw diff exceeded 4 MiB scan cap")
        results.append({
            "ruleId": "adaptorch/diff-integrity",
            "level": "warning",
            "message": {"text": "Diff scan integrity notice: " + "; ".join(details) + "."},
            "locations": _location(".github/workflows", 1),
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
) -> str:
    """Write canonical SARIF 2.1.0 JSON to *path* and return its SHA-256 hex digest."""
    payload = build_sarif_log(bundle, advice, fail_on_secrets=fail_on_secrets)
    raw = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("xb") as fh:
        fh.write(raw)
    return hashlib.sha256(raw).hexdigest()
