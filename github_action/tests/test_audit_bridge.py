"""Exercise audit wiring with a synthetic CLI and a mock receipt transport."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from test_git_diff_and_pr import ROOT, init_git_repo, parse_outputs

sys.path.insert(0, str(ROOT / "github_action"))
import main
import audit_bridge

RUN_ID = "rcpt_" + "1" * 16


def verdict(status: str) -> dict:
    return {
        "schema_version": "coarse-receipt-verdict/v1", "status": status, "run_id": RUN_ID,
        "correctness_claim": False, "attestation_sig": "2" * 64,
    }


class AuditBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        init_git_repo(self.repo)
        self.git("checkout", "-b", "change")
        (self.repo / "src/billing.py").write_text("PRICE = 29\n", encoding="utf-8")
        self.git("commit", "-am", "change price")
        self.output = self.root / "out"
        self.summary = self.root / "summary"
        self.cli = self.root / "adaptorch"
        self.packet = {
            "schema_version": "execution-receipt-packet/v1", "run_id": RUN_ID,
            "git_rev_hash": self.git("rev-parse", "HEAD"), "diff_sha256": "3" * 64,
            "added_lines": 1, "deleted_lines": 1, "sanitization_checked": True,
            "agent_claim_tests_passed": True,
            "tampering_signals": {
                "trivialized_assertions_count": 0, "deleted_assertions_count": 0,
                "added_skip_xfail_count": 0, "new_mock_patch_count": 0,
                "test_files_modified_count": 0, "prod_files_modified_count": 1,
            },
            "command_outcomes": [{
                "command_category": "test", "command_sha256": "4" * 64, "executed": True,
                "exit_code": 0, "duration_ms": 3, "stdout_sha256": "5" * 64, "timed_out": False,
            }],
        }
        self.env = {
            "GITHUB_OUTPUT": str(self.output), "GITHUB_STEP_SUMMARY": str(self.summary),
            "GITHUB_WORKSPACE": str(self.repo), "AO_DIFF_BASE_REF": "main",
            "AO_API_KEY": "ado_fixture", "AO_GITHUB_TOKEN": "test-token",
            "AO_AUDIT_COMMAND": "pytest -q", "AO_COMMENT_ON_PR": "true",
            "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
        }
        self.write_cli()
        transport = patch.object(audit_bridge, "HTTPTransport", autospec=True)
        self.transport = transport.start()
        self.addCleanup(transport.stop)
        self.request = self.transport.return_value.request
        self.request.return_value = verdict("PASS")
        comment = patch.object(main, "post_or_update_pr_comment", return_value="updated")
        self.comment = comment.start()
        self.addCleanup(comment.stop)

    def git(self, *args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, stderr=subprocess.DEVNULL, text=True,
        ).strip()

    def write_cli(self, status="PASS", *, code=None, response=None) -> None:
        if response is None:
            response = json.dumps({
                "packet": self.packet, "verdict": verdict(status), "debug": "PRIVATE-CLI-TEXT",
            })
        if code is None:
            code = {"PASS": 0, "HOLD": 2, "FAIL": 1}[status]
        self.cli.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "assert not any(k.startswith(('AO_', 'GITHUB_', 'ADAPTORCH_')) for k in os.environ)\n"
            f"assert sys.argv[1:] == ['audit', '--base-ref', '{self.git('rev-parse', 'main')}', "
            "'--cmd', 'pytest -q', '--claim-tests-passed', '--json']\n"
            "print('PRIVATE-CLI-ERROR', file=sys.stderr)\n"
            f"print({response!r})\nraise SystemExit({code})\n",
            encoding="utf-8",
        )
        self.cli.chmod(0o700)

    def invoke(self, **extra: str) -> tuple[int, dict[str, str]]:
        self.output.write_text("")
        self.summary.write_text("")
        logs = io.StringIO()
        with patch.dict(os.environ, {**self.env, **extra}, clear=True), redirect_stderr(logs), redirect_stdout(logs):
            rc = main.main()
        for secret in ("PRIVATE-CLI", "ado_fixture", "test-token"):
            self.assertNotIn(secret, logs.getvalue() + self.summary.read_text() + self.output.read_text())
        return rc, parse_outputs(self.output)

    def test_sixth_row_single_comment_and_key_does_not_imply_upload(self) -> None:
        self.write_cli("HOLD")
        rc, out = self.invoke()
        self.assertEqual(rc, 0)
        self.assertEqual(out["audit-verdict"], "HOLD")
        self.assertEqual(out["audit-upload-status"], "disabled")
        self.assertEqual(len(out["pesco-checks"].split(",")), 6)
        self.assertTrue(out["pesco-checks"].endswith("test-tampering=HOLD"))
        self.comment.assert_called_once()
        body = self.comment.call_args.args[0]
        self.assertEqual(body, self.summary.read_text())
        self.assertIn("REVIEW", body)
        self.assertIn("Audit `HOLD`", body)
        self.assertNotIn("review is sufficient", body)
        self.assertIn("correctness_claim: false", body)
        self.assertEqual(body.count("test-tampering"), 1)
        for text in ("utm_campaign", "PRIVATE-CLI", "ado_fixture", "test-token", "signed receipt"):
            self.assertNotIn(text, body)
        self.transport.assert_not_called()

    def test_verdict_policy_matrix_and_existing_gates(self) -> None:
        for status in ("PASS", "HOLD", "FAIL"):
            self.write_cli(status)
            for policy, blocks in (("never", ()), ("fail", ("FAIL",)), ("hold", ("FAIL", "HOLD"))):
                with self.subTest(status=status, policy=policy):
                    rc, out = self.invoke(AO_API_KEY="", AO_AUDIT_FAIL_ON=policy)
                    self.assertEqual(rc, int(status in blocks))
                    self.assertEqual(out["audit-verdict"], status)
                    self.assertEqual(out["status"], "FAILED" if rc else "SUCCEEDED")
        self.write_cli()
        rc, out = self.invoke(AO_CHECK_COMMAND=f'{sys.executable} -c "raise SystemExit(4)"')
        self.assertEqual(rc, 1)
        self.assertEqual(out["check-exit-code"], "4")
        self.assertEqual(out["audit-verdict"], "PASS")
        self.transport.assert_not_called()

    def test_post_only_validated_packet_to_fixed_endpoint(self) -> None:
        rc, out = self.invoke(AO_AUDIT_UPLOAD="true", AO_API_URL="https://other.invalid")
        self.assertEqual(rc, 0)
        self.assertEqual(out["audit-upload-status"], "accepted")
        self.assertEqual(self.transport.call_args.args[0].api_url, "https://adaptorch.com")
        self.request.assert_called_once()
        spec = self.request.call_args.args[0]
        self.assertEqual((spec.method, spec.path), ("POST", "/v1/receipts/audit"))
        self.assertEqual(spec.payload, self.packet)
        self.transport.return_value.close.assert_called_once()
        self.assertNotIn("PRIVATE-CLI", self.summary.read_text())

    def test_bad_upload_never_claims_receipt_or_retries(self) -> None:
        for response in ({}, verdict("FAIL"), dict(verdict("PASS"), run_id="unrelated")):
            self.request.return_value = response
            self.request.reset_mock()
            rc, out = self.invoke(AO_AUDIT_UPLOAD="true", AO_AUDIT_FAIL_ON="fail")
            self.assertEqual((rc, out["audit-verdict"], out["audit-upload-status"]), (1, "PASS", "error"))
            self.assertNotIn("accepted", self.summary.read_text())
            self.request.assert_called_once()
        self.request.side_effect = OSError("internal details")
        rc, out = self.invoke(AO_AUDIT_UPLOAD="true")
        self.assertEqual((rc, out["audit-upload-status"]), (0, "error"))
        self.assertNotIn("internal details", self.summary.read_text())

    def test_malformed_packet_and_cli_exit_are_never_uploaded(self) -> None:
        for value in (
            dict(self.packet, raw_source="secret"), dict(self.packet, git_rev_hash="0" * 40),
            dict(self.packet, sanitization_checked=False),
            dict(self.packet, tampering_signals={**self.packet["tampering_signals"], "path": "/tmp"}),
            dict(self.packet, command_outcomes=[{**self.packet["command_outcomes"][0], "stdout": "raw"}]),
            dict(self.packet, run_id="unknown-id"),
        ):
            self.write_cli(response=json.dumps({"packet": value, "verdict": verdict("PASS")}))
            rc, out = self.invoke(AO_AUDIT_UPLOAD="true", AO_AUDIT_FAIL_ON="hold")
            self.assertEqual((rc, out["audit-verdict"], out["audit-upload-status"]), (1, "ERROR", "skipped"))
        for response in ("invalid", "{}", "x" * 65537,
                         json.dumps({"packet": self.packet, "verdict": dict(verdict("PASS"), correctness_claim=True)})):
            self.write_cli(response=response)
            self.assertEqual(self.invoke(AO_AUDIT_UPLOAD="true")[1]["audit-verdict"], "ERROR")
        self.write_cli("HOLD", code=0)
        self.assertEqual(self.invoke(AO_AUDIT_UPLOAD="true")[1]["audit-verdict"], "ERROR")
        self.transport.assert_not_called()

    def test_invalid_settings_do_not_run_cli_or_submit(self) -> None:
        for inputs in (
            {"AO_AUDIT_FAIL_ON": "sometimes"}, {"AO_AUDIT_COMMAND": "", "AO_AUDIT_UPLOAD": "true"},
            {"AO_AUDIT_UPLOAD": "true", "AO_API_KEY": ""}, {"AO_AUDIT_UPLOAD": "maybe"},
            {"AO_AUDIT_COMMAND": "pytest ; echo bad"}, {"AO_DIFF_PATHS": "src"},
            {"AO_INCLUDE_GIT_DIFF": "true"}, {"AO_PROMPT": "remote"}, {"AO_VERIFICATION": "required"},
            {"GITHUB_EVENT_NAME": "pull_request_target"},
        ):
            with self.subTest(inputs=inputs), patch.object(main, "run_audit") as run:
                self.assertEqual(self.invoke(**inputs)[0], 1)
                run.assert_not_called()
        self.transport.assert_not_called()

    def test_unfetched_pr_base_never_falls_back_to_last_commit(self) -> None:
        rc, out = self.invoke(
            GITHUB_EVENT_NAME="pull_request", GITHUB_BASE_REF="not-fetched", AO_DIFF_BASE_REF="",
        )
        self.assertEqual(rc, 1)
        self.assertNotIn("audit-verdict", out)
        self.transport.assert_not_called()

    def test_fork_upload_refused_before_running_code(self) -> None:
        event = self.root / "event.json"
        event.write_text(json.dumps({"pull_request": {"head": {"repo": {"full_name": "other/fork"}}}}))
        with patch.object(main, "run_audit") as run:
            rc, _ = self.invoke(
                GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH=str(event),
                GITHUB_REPOSITORY="my/repo", AO_AUDIT_UPLOAD="true",
            )
            self.assertEqual(rc, 1)
            run.assert_not_called()
        self.transport.assert_not_called()

    def test_missing_cli_or_dirty_checkout_is_visible(self) -> None:
        (self.repo / "src/billing.py").write_text("PRICE = 39\n")
        rc, out = self.invoke(AO_AUDIT_FAIL_ON="fail")
        self.assertEqual((rc, out["audit-verdict"]), (1, "ERROR"))
        self.cli.rename(self.repo / "adaptorch")
        rc, out = self.invoke(PATH=str(self.repo) + os.pathsep + os.environ["PATH"])
        self.assertEqual((rc, out["audit-verdict"]), (0, "ERROR"))
        self.assertIn("outside the checkout", self.summary.read_text())
        self.transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
