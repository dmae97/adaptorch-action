"""GitHub Action adapter for AdaptOrch PR Diff Guard (no API key) and remote API client.

Zero proprietary engine algorithms, tampering heuristics, or verdict formulas live here.
Zero BYOK: per-request provider credentials (X-Provider* / X-BYOK*) are permanently disabled.
Without api-key, runs keyless local PESCO-LITE PR Guard + SARIF 2.1.0 + Zero-Source receipt.
With api-key, submits runs (with optional sanitized git diff) to the remote AdaptOrch service.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import uuid
from pathlib import Path
from typing import NoReturn

# Use the client checked out with the action's exact Git ref, without installing
# a package or importing anything from the private engine.
ACTION_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ACTION_DIR))
sys.path.insert(0, str(ACTION_DIR.parent / "packages/adaptorch-client/src"))

from adaptorch_client import (
    AdaptOrchAPIError,
    AdaptOrchClient,
    ClientConfig,
    PollPolicy,
)
from adaptorch_client.json_limits import require_json_depth
from git_diff import (
    DEFAULT_CHECK_TIMEOUT_SECONDS,
    DEFAULT_DIFF_MAX_BYTES,
    MAX_DIFF_MAX_BYTES,
    MIN_DIFF_MAX_BYTES,
    collect_git_diff,
    format_diff_context,
    parse_pathspecs,
    redact_secrets,
    resolve_base_commit,
    run_check_command,
    sanitized_check_env,
    split_command,
)
from pesco_lite import evaluate_pesco_lite, with_test_gate
from pr_comment import (
    code_cell,
    escape_annotation_data,
    escape_annotation_prop,
    format_pr_guard_markdown,
    format_report_markdown,
    format_setup_failure,
    post_or_update_pr_comment,
)
from receipt import write_zero_source_receipt
from sarif import write_sarif_file
from test_gate import MAX_LISTED_TESTS, format_gate_markdown, gate_receipt, open_gate
from test_gate import MODES as GATE_MODES

MAX_INPUT_BYTES = 1024 * 1024
MAX_PROMPT_BYTES = 64 * 1024
DEFAULT_DIFF_PROMPT = (
    "Review this pull request git diff and report execution and verification evidence."
)
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
OUTPUT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
SAFE_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
RESULTS = {"OK", "DEGRADED", "FAILED"}
EVALUATIONS = {
    "PENDING", "RUNNING", "COMPLETED", "PASSED", "FAILED", "NOT_RUN", "ERROR",
    "INCONCLUSIVE", "SKIPPED",
}
VERIFICATIONS = {"PASSED", "FAILED", "NOT_RUN", "INCONCLUSIVE"}
BYOK_REMOVED_MESSAGE = (
    "byok_removed: Per-request BYOK provider inputs (provider, provider-model, provider-api-key) "
    "are disabled. Omit them and use keyless PESCO-LITE mode or hosted api-key only."
)


class ActionError(Exception):
    """A fixed, user-facing message that never includes the task or credentials."""


def fail(message: str) -> NoReturn:
    raise ActionError(message)


def parse_bool(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    fail(f"{name} must be true or false.")


def write_output(name: str, value: str) -> None:
    if not OUTPUT_NAME_RE.fullmatch(name):
        fail("Invalid GITHUB_OUTPUT variable name.")
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        fail("GITHUB_OUTPUT is required when running this action.")
    delimiter = f"adaptorch_{uuid.uuid4().hex}"
    while delimiter in value:
        delimiter = f"adaptorch_{uuid.uuid4().hex}"
    with open(path, "a", encoding="utf-8") as output:
        output.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def write_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path or not markdown:
        return
    needs_newline = False
    summary_path = Path(path)
    if summary_path.is_file() and summary_path.stat().st_size > 0:
        with summary_path.open("rb") as existing:
            existing.seek(-1, os.SEEK_END)
            needs_newline = existing.read(1) != b"\n"
    with open(path, "a", encoding="utf-8") as output:
        if needs_newline:
            output.write("\n")
        output.write(markdown)


def set_output(values: dict[str, str], name: str, value: str) -> None:
    write_output(name, value)
    values[name] = value


def number(name: str, default: str, lower: int, upper: int) -> int:
    value = os.environ.get(name, "").strip() or default
    if not re.fullmatch(r"[0-9]{1,7}", value):
        fail(f"{name} must be an integer between {lower} and {upper}.")
    parsed = int(value)
    if not lower <= parsed <= upper:
        fail(f"{name} must be an integer between {lower} and {upper}.")
    return parsed


def workspace_root() -> Path:
    workspace = os.environ.get("GITHUB_WORKSPACE", "")
    if not workspace:
        fail("GITHUB_WORKSPACE is required when running this action.")
    root = Path(workspace).resolve()
    if not root.is_dir():
        fail("GITHUB_WORKSPACE must point to an existing directory.")
    return root


def workspace_path(value: str, *, new_file: bool = False) -> Path:
    if not value or Path(value).is_absolute() or "\x00" in value:
        fail("Input and output paths must be relative to GITHUB_WORKSPACE.")
    root = workspace_root()
    try:
        path = (root / value).resolve()
        path.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        fail("Input and output paths must stay inside GITHUB_WORKSPACE.")
    if new_file and (path.exists() or not path.parent.is_dir()):
        fail("The output file path must not exist and its parent directory must exist.")
    return path


def read_input_file(name: str) -> str:
    try:
        path = workspace_path(name)
        if not path.is_file():
            fail("The run specification or context file must be a regular file.")
        with path.open("rb") as file:
            data = file.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            fail("The run specification or context file exceeds 1 MiB.")
        return data.decode("utf-8")
    except ActionError:
        raise
    except (OSError, UnicodeError):
        fail("Cannot read the run specification or context file as UTF-8.")


def _parse_finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        fail("The run specification must contain valid finite JSON numbers.")
    return value


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            fail("The run specification must not contain duplicate JSON keys.")
        result[key] = value
    return result


def make_spec(prompt: str, spec_file: str, context_file: str) -> dict:
    if context_file and not prompt.strip():
        fail("context-file can only be used together with prompt.")
    if prompt.strip():
        if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
            fail("The prompt exceeds 64 KiB.")
        result: dict[str, object] = {
            "subtasks": [{"id": "github-action", "description": prompt}],
            "dependencies": [],
        }
        if context_file:
            result["global_context"] = read_input_file(context_file)
        return result
    raw_spec = read_input_file(spec_file)
    try:
        require_json_depth(raw_spec)

        def reject_constant(_value: str) -> NoReturn:
            fail("The run specification must contain valid JSON.")

        result = json.loads(
            raw_spec,
            object_pairs_hook=_unique_json_object,
            parse_constant=reject_constant,
            parse_float=_parse_finite_float,
        )
    except ActionError:
        raise
    except (AdaptOrchAPIError, ValueError, RecursionError):
        fail("The run specification must contain valid JSON.")
    if not isinstance(result, dict) or not isinstance(result.get("subtasks"), list):
        fail("The run specification must be an object with a non-empty subtasks array.")
    if not 1 <= len(result["subtasks"]) <= 50 or not all(
        isinstance(item, dict) for item in result["subtasks"]
    ):
        fail("The run specification must contain 1 to 50 subtask objects.")
    return result


def attach_git_diff(spec: dict, diff_context: str) -> None:
    existing = spec.get("global_context")
    if isinstance(existing, str) and existing.strip():
        combined = f"{existing}\n\n{diff_context}"
    else:
        combined = diff_context
    if len(combined.encode("utf-8")) > MAX_INPUT_BYTES:
        fail("Combined context-file and git diff exceed 1 MiB.")
    spec["global_context"] = combined


def value_or_unknown(value: str | None, allowed: set[str]) -> str:
    if value is None:
        return "NOT_REPORTED"
    return value if value in allowed else "UNKNOWN"


def valid_run_id(value: str, secrets: tuple[str, ...]) -> str:
    if not RUN_ID.fullmatch(value) or any(secret and secret in value for secret in secrets):
        fail("The run ID is invalid or unsafe to report.")
    return value


def _github_api_url() -> str:
    return (
        os.environ.get("AO_GITHUB_API_URL", "").strip()
        or os.environ.get("GITHUB_API_URL", "").strip()
        or "https://api.github.com"
    )


def _waiver_label() -> str:
    """The configured label, when adding it started this run.

    A label stays on a pull request after a new push. Reading only the event that added it
    ties the approval to the commit that a person looked at.
    """
    wanted = os.environ.get("AO_GATE_WAIVER_LABEL", "").strip()
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        added = event["label"]["name"] if event["action"] == "labeled" else ""
    except (KeyError, OSError, TypeError, ValueError):
        return ""
    return wanted if wanted and wanted == added else ""


def execute_pr_guard(values: dict[str, str], summary_holder: list[str]) -> None:
    """Zero-API-Key Local PESCO-LITE Advisor, PR Diff Guard, SARIF & Zero-Source Receipt."""
    diff_base_ref = os.environ.get("AO_DIFF_BASE_REF", "")
    diff_paths_raw = os.environ.get("AO_DIFF_PATHS", "")
    diff_exclude_raw = os.environ.get("AO_DIFF_EXCLUDE", "")
    diff_max_bytes = number(
        "AO_DIFF_MAX_BYTES",
        str(DEFAULT_DIFF_MAX_BYTES),
        MIN_DIFF_MAX_BYTES,
        MAX_DIFF_MAX_BYTES,
    )
    check_command = os.environ.get("AO_CHECK_COMMAND", "").strip()
    check_timeout = number(
        "AO_CHECK_TIMEOUT_SECONDS",
        str(DEFAULT_CHECK_TIMEOUT_SECONDS),
        5,
        3600,
    )
    fail_on_secrets = parse_bool("AO_FAIL_ON_SECRETS", default=True)
    fail_on_zero_tests = parse_bool("AO_FAIL_ON_ZERO_TESTS", default=False)
    annotations_enabled = parse_bool("AO_ANNOTATIONS", default=True)
    max_pr_size = os.environ.get("AO_MAX_PR_SIZE", "off").strip() or "off"
    sarif_file = os.environ.get("AO_SARIF_FILE", "").strip()
    receipt_file = os.environ.get("AO_RECEIPT_FILE", "").strip()
    comment_on_pr = parse_bool("AO_COMMENT_ON_PR", default=True)
    github_token = os.environ.get("AO_GITHUB_TOKEN", "")
    github_api_url = _github_api_url()
    gate_mode = os.environ.get("AO_TEST_GATE", "").strip().lower() or "off"
    if gate_mode not in GATE_MODES:
        fail("test-gate must be off, report, or enforce.")
    if gate_mode != "off" and not check_command:
        fail("test-gate needs a check-command that runs your tests.")

    sarif_target = workspace_path(sarif_file, new_file=True) if sarif_file else None
    receipt_target = workspace_path(receipt_file, new_file=True) if receipt_file else None

    try:
        include_paths = parse_pathspecs(diff_paths_raw, field_name="diff-paths")
        exclude_patterns = parse_pathspecs(diff_exclude_raw, field_name="diff-exclude")
        bundle = collect_git_diff(
            workspace_root(),
            base_ref=diff_base_ref,
            include_paths=include_paths,
            exclude_patterns=exclude_patterns,
            max_bytes=diff_max_bytes,
            runtime_secrets=(github_token,),
        )
    except ValueError as exc:
        fail(str(exc))

    check_outcome = None
    gate = None
    if check_command:
        try:
            if gate_mode == "off":
                check_outcome = run_check_command(
                    workspace_root(),
                    check_command,
                    timeout_seconds=check_timeout,
                )
            else:
                # The tests run code of this change, so what judges it is read before they start.
                base_commit, waiver = resolve_base_commit(workspace_root(), diff_base_ref), _waiver_label()
                with open_gate(
                    workspace_root(),
                    split_command(check_command),
                    environment=sanitized_check_env(),
                    timeout_seconds=check_timeout,
                    pattern=os.environ.get("AO_TEST_REPORT", ""),
                    prove=parse_bool("AO_TEST_PROOF", default=True),
                ) as session:
                    argv, settings = session.command()
                    check_outcome = run_check_command(
                        workspace_root(),
                        check_command,
                        timeout_seconds=check_timeout,
                        extra_env=settings,
                        argv=argv,
                    )
                    gate = session.judge(check_outcome.exit_code, base_commit, waiver=waiver)
        except ValueError as exc:
            fail(str(exc))

    try:
        advice = evaluate_pesco_lite(
            bundle,
            check_outcome=check_outcome,
            fail_on_secrets=fail_on_secrets,
            max_pr_size=max_pr_size,
            fail_on_zero_tests=fail_on_zero_tests,
            workspace=workspace_root(),
        )
    except ValueError as exc:
        fail(str(exc))

    secret_total = max(len(bundle.secret_alerts), bundle.total_secret_alerts)
    ci_hazards_total = max(len(bundle.ci_hazards), bundle.total_ci_hazards)
    secret_blocked = fail_on_secrets and secret_total > 0
    check_failed = check_outcome is not None and check_outcome.exit_code != 0
    size_blocked = advice.size_exceeded
    zero_test_blocked = fail_on_zero_tests and bundle.source_files > 0 and bundle.test_files == 0
    gate_blocked = gate is not None and gate.blocks(gate_mode)
    if gate is not None:
        advice = with_test_gate(advice, gate.verdict, gate.reasons, blocked=gate_blocked)
    blocked = secret_blocked or check_failed or size_blocked or zero_test_blocked or gate_blocked

    sarif_sha = ""
    if sarif_target is not None:
        try:
            sarif_sha = write_sarif_file(
                sarif_target,
                bundle,
                advice,
                fail_on_secrets=fail_on_secrets,
                test_edits=gate.edits if gate is not None else (),
            )
        except OSError:
            fail("Could not write the requested SARIF file.")

    receipt_sha = ""
    if receipt_target is not None:
        try:
            receipt_sha = write_zero_source_receipt(
                receipt_target,
                bundle,
                advice,
                check_outcome=check_outcome,
                blocked=blocked,
                test_gate=gate_receipt(gate, gate_mode) if gate is not None else None,
            )
        except OSError:
            fail("Could not write the requested Zero-Source receipt file.")

    plan_json = json.dumps(advice.to_plan_payload(), sort_keys=True, separators=(",", ":"))

    set_output(values, "status", "FAILED" if blocked else "SUCCEEDED")
    set_output(values, "pesco-mode", advice.mode)
    set_output(values, "pesco-topology", advice.topology)
    set_output(values, "pesco-risk", advice.risk)
    set_output(values, "pesco-reason", advice.reason)
    set_output(values, "pesco-checks", advice.checks_summary())
    set_output(values, "pesco-plan-json", plan_json)
    set_output(values, "diff-sha256", bundle.diff_sha256)
    set_output(values, "diff-files", str(bundle.changed_files))
    set_output(values, "diff-bytes", str(bundle.diff_bytes))
    set_output(values, "diff-truncated", "true" if bundle.truncated else "false")
    set_output(values, "pr-size", bundle.size_label)
    set_output(values, "additions", str(bundle.additions))
    set_output(values, "deletions", str(bundle.deletions))
    set_output(values, "test-files", str(bundle.test_files))
    set_output(values, "ci-files", str(bundle.ci_files))
    set_output(values, "ci-hazards", str(ci_hazards_total))
    set_output(values, "binary-files", str(bundle.binary_files))
    set_output(values, "secret-alerts", str(secret_total))
    if sarif_sha:
        set_output(values, "sarif-sha256", sarif_sha)
    if receipt_sha:
        set_output(values, "receipt-sha256", receipt_sha)
    if check_outcome is not None:
        set_output(values, "check-exit-code", str(check_outcome.exit_code))
    if gate is not None:
        for name, value in (
            ("gate-verdict", gate.verdict),
            ("gate-reasons", ",".join(gate.reasons)),
            ("tests-executed", gate.executed),
            ("tests-skipped", gate.skipped),
            ("base-tests-gone", len(gate.lost())),
            ("base-tests-changed", len(gate.changed)),
            ("tests-edited", gate.edited),
            ("tests-failing-before", None if gate.proven is None else len(gate.proven)),
            ("gate-suite-runs", gate.suite_runs),
        ):
            set_output(values, name, "unknown" if value is None else str(value))

    if annotations_enabled:
        level = "error" if fail_on_secrets else "warning"
        for alert in bundle.secret_alerts:
            safe_file = escape_annotation_prop(alert.file)
            safe_msg = escape_annotation_data(
                f"Potential credential or sensitive file change detected ({alert.rule})."
            )
            print(
                f"::{level} file={safe_file},line={alert.line},"
                f"title=AdaptOrch Secret Guard ({escape_annotation_prop(alert.rule)})::"
                f"{safe_msg}",
                flush=True,
            )
        for ci_path in bundle.ci_paths:
            safe_file = escape_annotation_prop(ci_path)
            print(
                f"::warning file={safe_file},line=1,title=AdaptOrch CI Workflow Touch::"
                "CI/workflow definition modified; verify permissions and commit-SHA pinning.",
                flush=True,
            )
        for hazard in bundle.ci_hazards:
            safe_file = escape_annotation_prop(hazard.file)
            safe_rule = escape_annotation_prop(hazard.rule)
            safe_msg = escape_annotation_data(
                f"CI supply-chain hazard detected ({hazard.rule})."
            )
            print(
                f"::warning file={safe_file},line={hazard.line},"
                f"title=AdaptOrch CI Hazard ({safe_rule})::{safe_msg}",
                flush=True,
            )
        for edit in gate.edits[:MAX_LISTED_TESTS] if gate is not None else ():
            what = edit.what.partition(" ")[0]
            place = f"file={escape_annotation_prop(edit.path)}," if edit.path else ""
            place += f"line={edit.line}," if edit.path and what != "removed" else ""
            print(
                f"::warning {place}title={escape_annotation_prop(edit.title())}::"
                f"{escape_annotation_data(edit.test)}",
                flush=True,
            )
        if bundle.shallow_clone:
            print(
                "::warning title=AdaptOrch Shallow Clone::"
                "Shallow git history detected; configure actions/checkout with fetch-depth: 0.",
                flush=True,
            )

    markdown = format_pr_guard_markdown(
        bundle,
        check_outcome=check_outcome,
        blocked=blocked,
        pesco_advice=advice,
        receipt_sha256=receipt_sha,
        gate_markdown=format_gate_markdown(
            gate, gate_mode, code_cell, lambda text: redact_secrets(text, (github_token,)),
        ) if gate is not None else "",
    )
    summary_holder.append(markdown)

    if comment_on_pr:
        pr_action = post_or_update_pr_comment(
            markdown,
            github_token=github_token,
            github_api_url=github_api_url,
        )
        set_output(values, "pr-comment-action", pr_action)
    else:
        set_output(values, "pr-comment-action", "disabled")

    print(
        f"AdaptOrch PESCO-LITE: topology={advice.topology}, risk={advice.risk}, "
        f"size={bundle.size_label}, files={bundle.changed_files} "
        f"(+{bundle.additions}/-{bundle.deletions}), "
        f"test_files={bundle.test_files}, ci_files={bundle.ci_files}, "
        f"ci_hazards={ci_hazards_total}, secret_alerts={secret_total}",
        flush=True,
    )

    if secret_blocked:
        fail(
            f"Detected {secret_total} potential secret or sensitive-file change(s); "
            "inspect flagged changes and remove any exposed credentials."
        )
    if check_failed and check_outcome is not None:
        fail(f"check-command exited with code {check_outcome.exit_code}.")
    if size_blocked:
        fail(
            f"PR size {bundle.size_label} meets or exceeds max-pr-size={max_pr_size.upper()}; "
            "split the PR or adjust max-pr-size."
        )
    if zero_test_blocked:
        fail(
            f"{bundle.source_files} source file(s) changed with 0 test files updated "
            "(fail-on-zero-tests is enabled)."
        )
    if gate_blocked and gate is not None:
        fail(f"The test gate says {gate.verdict} ({', '.join(gate.reasons)}). See the job summary.")


def execute(values: dict[str, str], summary_holder: list[str]) -> None:
    # Fail before any network call if the runner cannot retain outputs.
    if not os.environ.get("GITHUB_OUTPUT"):
        fail("GITHUB_OUTPUT is required when running this action.")
    token = os.environ.get("AO_API_KEY", "").strip()
    provider = os.environ.get("AO_PROVIDER", "").strip()
    model = os.environ.get("AO_PROVIDER_MODEL", "").strip()
    provider_key = os.environ.get("AO_PROVIDER_KEY", "").strip()
    prompt = os.environ.get("AO_PROMPT", "")
    spec_file = os.environ.get("AO_SPEC_FILE", "")
    context_file = os.environ.get("AO_CONTEXT_FILE", "")
    resume = os.environ.get("AO_RESUME_RUN_ID", "")
    idempotency = os.environ.get("AO_IDEMPOTENCY_KEY", "")
    report_file = os.environ.get("AO_REPORT_FILE", "")

    # Zero-BYOK fail-closed boundary: reject any per-request provider credentials immediately.
    if any((provider, model, provider_key)):
        fail(BYOK_REMOVED_MESSAGE)

    if not token:
        remote_only = any((
            prompt.strip(),
            spec_file,
            resume,
            report_file,
        ))
        if remote_only:
            fail("api-key is required for remote runs. Store it in GitHub Actions secrets.")
        execute_pr_guard(values, summary_holder)
        return

    if (os.environ.get("AO_TEST_GATE", "").strip().lower() or "off") != "off":
        fail("test-gate works without api-key only. Put the hosted run into a step of its own.")
    verification = os.environ.get("AO_VERIFICATION", "") or "report"
    include_git_diff = parse_bool("AO_INCLUDE_GIT_DIFF", default=False)
    diff_base_ref = os.environ.get("AO_DIFF_BASE_REF", "")
    diff_paths_raw = os.environ.get("AO_DIFF_PATHS", "")
    diff_exclude_raw = os.environ.get("AO_DIFF_EXCLUDE", "")
    comment_on_pr = parse_bool("AO_COMMENT_ON_PR", default=True)
    github_token = os.environ.get("AO_GITHUB_TOKEN", "")
    github_api_url = _github_api_url()

    if resume and (
        idempotency
        or context_file
        or include_git_diff
        or diff_base_ref
        or diff_paths_raw
        or diff_exclude_raw
    ):
        fail("resume-run-id cannot be combined with submission inputs.")
    if include_git_diff:
        if sum(bool(value) for value in (prompt.strip(), spec_file)) > 1:
            fail("Choose at most one of prompt or run-spec-file when include-git-diff is true.")
        effective_prompt = prompt if (prompt.strip() or spec_file) else DEFAULT_DIFF_PROMPT
    else:
        if sum(bool(value) for value in (prompt.strip(), spec_file, resume)) != 1:
            fail("Choose exactly one of prompt, run-spec-file, and resume-run-id.")
        effective_prompt = prompt

    if verification not in {"off", "report", "required"}:
        fail("verification must be off, report, or required.")
    timeout = number("AO_WAIT_TIMEOUT", "180", 1, 3600)
    interval = number("AO_POLL_INTERVAL", "2", 1, 60)
    diff_max_bytes = number(
        "AO_DIFF_MAX_BYTES",
        str(DEFAULT_DIFF_MAX_BYTES),
        MIN_DIFF_MAX_BYTES,
        MAX_DIFF_MAX_BYTES,
    )
    target = workspace_path(report_file, new_file=True) if report_file else None
    secrets = (token, provider_key, github_token)
    spec = None if resume else make_spec(effective_prompt, spec_file, context_file)

    if include_git_diff:
        assert spec is not None
        try:
            include_paths = parse_pathspecs(diff_paths_raw, field_name="diff-paths")
            exclude_patterns = parse_pathspecs(diff_exclude_raw, field_name="diff-exclude")
            bundle = collect_git_diff(
                workspace_root(),
                base_ref=diff_base_ref,
                include_paths=include_paths,
                exclude_patterns=exclude_patterns,
                max_bytes=diff_max_bytes,
                runtime_secrets=secrets,
            )
        except ValueError as exc:
            fail(str(exc))
        attach_git_diff(spec, format_diff_context(bundle))
        set_output(values, "diff-sha256", bundle.diff_sha256)
        set_output(values, "diff-files", str(bundle.changed_files))
        set_output(values, "diff-bytes", str(bundle.diff_bytes))
        set_output(values, "diff-truncated", "true" if bundle.truncated else "false")
        set_output(values, "pr-size", bundle.size_label)
        set_output(values, "additions", str(bundle.additions))
        set_output(values, "deletions", str(bundle.deletions))
        set_output(values, "test-files", str(bundle.test_files))
        set_output(values, "ci-files", str(bundle.ci_files))
        set_output(values, "ci-hazards", str(max(len(bundle.ci_hazards), bundle.total_ci_hazards)))
        set_output(values, "binary-files", str(bundle.binary_files))
        set_output(values, "secret-alerts", str(max(len(bundle.secret_alerts), bundle.total_secret_alerts)))

    if idempotency:
        try:
            if str(uuid.UUID(idempotency)) != idempotency.lower():
                fail("idempotency-key must be a hyphenated UUID.")
        except ValueError:
            fail("idempotency-key must be a hyphenated UUID.")
    elif not resume:
        idempotency = str(uuid.uuid4())
    if any(secret and secret == idempotency for secret in secrets):
        fail("idempotency-key must not be an API credential.")
    config = ClientConfig(os.environ.get("AO_API_URL", "") or "https://adaptorch.com", token)
    with AdaptOrchClient(config) as client:
        if resume:
            run_id = valid_run_id(resume, secrets)
        else:
            set_output(values, "idempotency-key", idempotency)
            print(f"AdaptOrch submission ID: {idempotency}", flush=True)
            assert spec is not None
            admitted = client.submit_run(spec, idempotency)
            run_id = valid_run_id(admitted.run_id, secrets)
        set_output(values, "run-id", run_id)
        print(f"AdaptOrch run ID: {run_id}", flush=True)
        observed = client.wait_for_run(
            run_id,
            policy=PollPolicy(
                timeout_seconds=timeout,
                interval_seconds=interval,
                max_polls=math.ceil(timeout / interval) + 1,
            ),
        )
        run = observed.run
        statuses = {"QUEUED", "RUNNING", "CANCELLING", "SUCCEEDED", "FAILED", "CANCELLED"}
        status = value_or_unknown(run.status.upper() if run else None, statuses)
        set_output(values, "status", status)
        if run is not None:
            set_output(values, "result-status", value_or_unknown(run.result_status, RESULTS))
            evaluation = value_or_unknown(run.evaluation_status, EVALUATIONS)
            set_output(values, "evaluation-status", evaluation)
        if observed.reason.value != "terminal":
            fail("Run observation stopped before a terminal state; resume with the run ID.")
        if status != "SUCCEEDED":
            fail("The AdaptOrch run did not succeed. Inspect the run ID in the dashboard.")
        verdict = "NOT_REQUESTED"
        if verification != "off":
            try:
                report = client.get_evidence(run_id)
                verdict = value_or_unknown(report.verification_status, VERIFICATIONS)
            except AdaptOrchAPIError:
                verdict = "UNAVAILABLE"
        set_output(values, "verification-status", verdict)
        markdown = format_report_markdown(values)
        summary_holder.append(markdown)
        if comment_on_pr:
            pr_action = post_or_update_pr_comment(
                markdown,
                github_token=github_token,
                github_api_url=github_api_url,
            )
            set_output(values, "pr-comment-action", pr_action)
        else:
            set_output(values, "pr-comment-action", "disabled")
        if target is not None:
            report = client.get_run_report(run_id, format="json")
            try:
                with target.open("xb") as output:
                    output.write(report.content)
            except OSError:
                fail("Could not create the requested report file.")
            set_output(values, "report-sha256", report.sha256)
        if verification == "required" and verdict != "PASSED":
            fail("Verification was not reported as PASSED; check the run evidence.")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    values: dict[str, str] = {}
    summary_holder: list[str] = []
    try:
        execute(values, summary_holder)
        return 0
    except ActionError as error:
        print(f"::error::{escape_annotation_data(str(error))}", file=sys.stderr)
    except AdaptOrchAPIError as error:
        status = error.status_code
        suffix = f" (HTTP {status})" if isinstance(status, int) and 100 <= status <= 599 else ""
        safe_code = (
            f" [{error.code}]"
            if isinstance(error.code, str) and SAFE_ERROR_CODE_RE.fullmatch(error.code)
            else ""
        )
        print(
            f"::error::{escape_annotation_data(f'AdaptOrch request or response failed{suffix}{safe_code}; use the same submission ID to recover.')}",
            file=sys.stderr,
        )
    except (OSError, ValueError, TypeError, OverflowError):
        print(
            "::error::Invalid configuration or local file error; check action inputs.",
            file=sys.stderr,
        )
    finally:
        try:
            if summary_holder:
                markdown = summary_holder[-1]
            elif os.environ.get("AO_API_KEY", "").strip():
                markdown = format_report_markdown(values)
            else:
                markdown = format_setup_failure()
            write_summary(markdown)
        except OSError:
            print("::warning::Could not write the AdaptOrch job summary.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
