"""Zero-Source deterministic execution receipt emitter (stdlib only).

Records only canonical hashes, structural counts, and PESCO-LITE check outcomes.
Never records source code, unified diff content, command stdout/stderr, or secrets.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from git_diff import CheckOutcome, GitDiffBundle
from pesco_lite import PescoLiteAdvice

RECEIPT_SCHEMA_VERSION = "adaptorch.action-receipt/v1"


def _canonical_digest(body: dict[str, object]) -> str:
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_zero_source_receipt(
    bundle: GitDiffBundle,
    advice: PescoLiteAdvice,
    *,
    check_outcome: CheckOutcome | None = None,
    blocked: bool = False,
    test_gate: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build a verifiable Zero-Source receipt containing zero source text or secrets."""
    check_block: dict[str, object] | None = None
    if check_outcome is not None:
        check_block = {
            "command_sha256": hashlib.sha256(check_outcome.command.encode("utf-8")).hexdigest(),
            "exit_code": check_outcome.exit_code,
            "duration_ms": check_outcome.duration_ms,
            "stdout_sha256": check_outcome.stdout_sha256,
        }

    body: dict[str, object] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "zero_source": True,
        "zero_byok": True,
        "is_correctness_proof": False,
        "mode": advice.mode,
        "status": "FAILED" if blocked else "SUCCEEDED",
        "base_ref": bundle.base_ref,
        "head_sha": bundle.head_sha,
        "diff_sha256": bundle.diff_sha256,
        "diff_bytes": bundle.diff_bytes,
        "diff_truncated": bundle.truncated,
        "raw_truncated": bundle.raw_truncated,
        "shallow_clone": bundle.shallow_clone,
        "counts": {
            "changed_files": bundle.changed_files,
            "source_files": bundle.source_files,
            "test_files": bundle.test_files,
            "docs_files": bundle.docs_files,
            "ci_files": bundle.ci_files,
            "ci_hazards": max(len(bundle.ci_hazards), bundle.total_ci_hazards),
            "binary_files": bundle.binary_files,
            "submodule_files": bundle.submodule_files,
            "lockfiles_changed": bundle.lockfiles_changed,
            "skipped_sensitive": bundle.skipped_sensitive,
            "secret_alerts": max(len(bundle.secret_alerts), bundle.total_secret_alerts),
            "additions": bundle.additions,
            "deletions": bundle.deletions,
            "test_net_deletions": bundle.test_net_deletions,
        },
        "pesco_lite": {
            "topology": advice.topology,
            "risk": advice.risk,
            "size_label": bundle.size_label,
            "size_exceeded": advice.size_exceeded,
            "modules_touched_count": len(advice.modules_touched),
            "checks": [
                {"name": item.name, "status": item.status}
                for item in advice.checks
            ],
            **(
                {
                    "module_graph": {
                        "edges_count": len(advice.module_graph.edges),
                        "waves_count": len(advice.module_graph.waves),
                        "cycles_count": len(advice.module_graph.cycles),
                        "coupling_density": advice.module_graph.coupling_density,
                    }
                }
                if advice.module_graph is not None
                else {}
            ),
        },
        "check_command": check_block,
        **({"test_gate": test_gate} if test_gate is not None else {}),
    }
    digest = _canonical_digest(body)
    return {**body, "receipt_sha256": digest}


def verify_zero_source_receipt(payload: dict[str, object]) -> bool:
    """Verify the self-digest and required Zero-Source/Zero-BYOK invariants."""
    if not isinstance(payload, dict):
        return False
    if payload.get("schema_version") != RECEIPT_SCHEMA_VERSION:
        return False
    if payload.get("zero_source") is not True or payload.get("zero_byok") is not True:
        return False
    if payload.get("is_correctness_proof") is not False:
        return False
    expected = payload.get("receipt_sha256")
    if not isinstance(expected, str) or len(expected) != 64:
        return False
    body = {k: v for k, v in payload.items() if k != "receipt_sha256"}
    return _canonical_digest(body) == expected


def write_zero_source_receipt(
    path: Path,
    bundle: GitDiffBundle,
    advice: PescoLiteAdvice,
    *,
    check_outcome: CheckOutcome | None = None,
    blocked: bool = False,
    test_gate: dict[str, object] | None = None,
) -> str:
    """Write canonical Zero-Source receipt JSON to *path* and return ``receipt_sha256``."""
    receipt = build_zero_source_receipt(
        bundle,
        advice,
        check_outcome=check_outcome,
        blocked=blocked,
        test_gate=test_gate,
    )
    raw = (json.dumps(receipt, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("xb") as fh:
        fh.write(raw)
    return str(receipt["receipt_sha256"])
