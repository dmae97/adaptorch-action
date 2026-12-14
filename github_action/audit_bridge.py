"""Opt-in adapter for the installed audit CLI. The Action never infers verdicts."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from adaptorch_client import AdaptOrchAPIError, ClientConfig
from adaptorch_client.transport import HTTPTransport, RequestSpec
from git_diff import GitDiffBundle, validate_git_ref

EXIT_CODES = {"PASS": 0, "HOLD": 2, "FAIL": 1}
DIGEST = re.compile("[0-9a-f]{64}")
COUNTS = {
    "trivialized_assertions_count", "deleted_assertions_count", "added_skip_xfail_count",
    "new_mock_patch_count", "test_files_modified_count", "prod_files_modified_count",
}


@dataclass(frozen=True, slots=True)
class AuditResult:
    status: str
    upload: str
    detail: str

    def blocks(self, policy: str) -> bool:
        if policy == "never":
            return False
        return (
            self.status in {"FAIL", "ERROR"} or self.upload == "error"
            or (policy == "hold" and self.status == "HOLD")
        )


def command_environment() -> dict[str, str]:
    # The test process must never inherit Action credentials, inputs or output files.
    names = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR", "VIRTUAL_ENV", "CI")
    env = {k: os.environ[k] for k in names if k in os.environ}
    env.update(PYTHONSAFEPATH="1", PYTHONNOUSERSITE="1", GIT_TERMINAL_PROMPT="0")
    return env


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Unexpected audit response.")


def _counts(data: dict, names: set[str]) -> bool:
    return all(type(data[k]) is int and 0 <= data[k] < 2**63 for k in names)


def _check_packet(packet: dict, head: str) -> None:
    # Closed v1 wire schema. Never post the CLI bundle or an unknown nested field.
    _require(set(packet) == {
        "schema_version", "run_id", "git_rev_hash", "diff_sha256", "added_lines",
        "deleted_lines", "tampering_signals", "command_outcomes",
        "agent_claim_tests_passed", "sanitization_checked",
    })
    _require(packet["schema_version"] == "execution-receipt-packet/v1")
    _require(bool(re.fullmatch(r"rcpt_[0-9a-f]{16}", packet["run_id"])))
    _require(packet["git_rev_hash"] == head and bool(re.fullmatch(r"[0-9a-f]{40,64}", head)))
    _require(bool(DIGEST.fullmatch(packet["diff_sha256"])))
    _require(packet["agent_claim_tests_passed"] is True and packet["sanitization_checked"] is True)
    _require(_counts(packet, {"added_lines", "deleted_lines"}))
    counts = packet["tampering_signals"]
    _require(isinstance(counts, dict) and set(counts) == COUNTS and _counts(counts, COUNTS))
    outcomes = packet["command_outcomes"]
    _require(isinstance(outcomes, list) and len(outcomes) == 1)
    cmd = outcomes[0]
    _require(isinstance(cmd, dict) and set(cmd) == {
        "command_category", "command_sha256", "stdout_sha256", "executed",
        "duration_ms", "exit_code", "timed_out",
    })
    _require(cmd["command_category"] in {"test", "lint", "build", "custom", "typecheck"})
    _require(all(DIGEST.fullmatch(cmd[k]) for k in ("command_sha256", "stdout_sha256")))
    _require(cmd["executed"] is True and _counts(cmd, {"duration_ms"}))
    code = cmd["exit_code"]
    _require(type(cmd["timed_out"]) is bool)
    _require(code is None if cmd["timed_out"] else type(code) is int and -255 <= code <= 255)


def _status(verdict: dict, run_id: str) -> str:
    _require(verdict["schema_version"] == "coarse-receipt-verdict/v1")
    _require(verdict["run_id"] == run_id and verdict["correctness_claim"] is False)
    _require(verdict["status"] in EXIT_CODES)
    return verdict["status"]


def _upload(packet: dict, token: str, status: str) -> None:
    # Separate process boundary: neither the CLI nor tests receive this key.
    transport = HTTPTransport(ClientConfig("https://adaptorch.com", token, timeout_seconds=15))
    try:
        response = transport.request(RequestSpec("POST", "/v1/receipts/audit", payload=packet))
        _require(_status(response, packet["run_id"]) == status)
        _require(bool(DIGEST.fullmatch(response["attestation_sig"])))
    finally:
        transport.close()


def _merge_base(workspace: Path, bundle: GitDiffBundle, env: dict[str, str]) -> str:
    # The CLI defaults to unstaged changes, which would miss committed PR edits.
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=workspace, env=env, check=True, timeout=30,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ).stdout.strip()

    base = validate_git_ref(bundle.base_ref)
    _require(bool(base) and base != "HEAD")
    git("diff", "--quiet", "--no-ext-diff", "--no-textconv", bundle.head_sha, "--")
    sha = git("merge-base", base, bundle.head_sha)
    _require(bool(re.fullmatch(r"[0-9a-f]{40,64}", sha)))
    return sha


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def run_audit(
    workspace: Path, bundle: GitDiffBundle, command: str, *, upload_token: str = "",
) -> AuditResult:
    upload = "skipped" if upload_token else "disabled"
    env = command_environment()
    executable = shutil.which("adaptorch", path=env.get("PATH", ""))
    if (
        not executable or not Path(executable).is_absolute()
        or Path(executable).resolve().is_relative_to(workspace)
    ):
        return AuditResult("ERROR", upload, "Install the audit CLI outside the checkout on the runner.")
    try:
        base = _merge_base(workspace, bundle, env)
    except (OSError, ValueError, subprocess.SubprocessError):
        return AuditResult("ERROR", upload, "Check the fetched base ref and tracked working tree.")
    try:
        proc = subprocess.run(
            [executable, "audit", "--base-ref", base, "--cmd", command,
             "--claim-tests-passed", "--json"],
            cwd=workspace, env=env, shell=False, timeout=150, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
        )
        _require(len(proc.stdout) <= 65536)
        data = json.loads(proc.stdout, object_pairs_hook=_unique)
        packet = data["packet"]
        _check_packet(packet, bundle.head_sha)
        status = _status(data["verdict"], packet["run_id"])
        _require(proc.returncode == EXIT_CODES[status])
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        return AuditResult("ERROR", upload, "Audit CLI failed or returned incompatible evidence.")
    detail = "Local test command and diff signals. No hosted receipt requested."
    if upload_token:
        try:
            _upload(packet, upload_token, status)
        except (AdaptOrchAPIError, OSError, ValueError, TypeError, KeyError, RecursionError):
            return AuditResult(status, "error", "Local result. Receipt upload could not be confirmed.")
        upload = "accepted"
        detail = "Local test command and diff signals. Zero-Source upload accepted."
    return AuditResult(status, upload, detail)
