"""End-to-end tests for Zero-Source local PR test audit mode."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ACTION = Path(__file__).resolve().parents[1] / "main.py"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_audit


class MockGitHubAPI(ThreadingHTTPServer):
    def __init__(self) -> None:
        self.comments: list[dict[str, object]] = []
        self.requests: list[tuple[str, str]] = []
        super().__init__(("127.0.0.1", 0), _GHHandler)


class _GHHandler(BaseHTTPRequestHandler):
    server: MockGitHubAPI

    def do_GET(self) -> None:
        self.server.requests.append(("GET", self.path))
        self._send(200, self.server.comments)

    def do_POST(self) -> None:
        self.server.requests.append(("POST", self.path))
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        comment = {"id": 101 + len(self.server.comments), "body": body["body"]}
        self.server.comments.append(comment)
        self._send(201, comment)

    def do_PATCH(self) -> None:
        self.server.requests.append(("PATCH", self.path))
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        cid = int(self.path.rsplit("/", 1)[-1])
        for item in self.server.comments:
            if item["id"] == cid:
                item["body"] = body["body"]
                self._send(200, item)
                return
        self._send(404, {"message": "not found"})

    def _send(self, code: int, payload: object) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: object) -> None:
        pass


def parse_outputs(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    result: dict[str, str] = {}
    while lines:
        key, delimiter = lines.pop(0).split("<<", 1)
        vals: list[str] = []
        while lines[0] != delimiter:
            vals.append(lines.pop(0))
        lines.pop(0)
        result[key] = "\n".join(vals)
    return result


def init_git_repo(root: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test User")
    tests_dir = root / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_billing.py").write_text(
        "import unittest\n\n"
        "class BillingTest(unittest.TestCase):\n"
        "    def test_refund(self):\n"
        "        self.assertEqual(1900, 1900)\n"
        "    def test_proration(self):\n"
        "        self.assertEqual(950, 950)\n",
        encoding="utf-8",
    )
    (tests_dir / "billing.spec.ts").write_text(
        'test("charges pro plan", () => {\n  expect(19).toBe(19);\n});\n',
        encoding="utf-8",
    )
    git("add", ".")
    git("commit", "-m", "base tests")


class LocalAuditActionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        init_git_repo(self.repo)
        self.output = self.root / "outputs"
        self.output.touch()
        self.summary = self.root / "summary"
        self.event = self.root / "event.json"
        self.event.write_text(json.dumps({"pull_request": {"number": 42}}), encoding="utf-8")
        self.gh = MockGitHubAPI()
        threading.Thread(target=self.gh.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.gh.shutdown()
        self.gh.server_close()
        self.temp.cleanup()

    def run_audit(
        self, **overrides: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
        self.output.write_text("", encoding="utf-8")
        self.summary.write_text("", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("AO_")}
        env.update({
            "GITHUB_WORKSPACE": str(self.repo),
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "GITHUB_REPOSITORY": "dmae97/demo-repo",
            "GITHUB_EVENT_PATH": str(self.event),
            "AO_GITHUB_API_URL": f"http://127.0.0.1:{self.gh.server_port}",
            "AO_GITHUB_TOKEN": "ghs_test_token_value",
            "AO_TEST_COMMAND": f"{sys.executable} -m unittest discover -s tests -v",
            "AO_BASE_REF": "main",
        })
        env.update(overrides)
        proc = subprocess.run(
            [sys.executable, "-I", str(ACTION)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc, parse_outputs(self.output)

    def _git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def test_clean_passing_pr_emits_pass_receipt_with_zero_api_key(self) -> None:
        self._git("checkout", "-b", "feat/clean")
        (self.repo / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        self._git("add", "app.py")
        self._git("commit", "-m", "add app")

        proc, out = self.run_audit(AO_REPORT_FILE="receipt.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["audit-status"], "PASS")
        self.assertEqual(out["tests-executed"], "2")
        self.assertEqual(out["finding-codes"], "")
        self.assertEqual(out["uploaded-source-bytes"], "0")
        self.assertEqual(out["pr-comment-action"], "created")
        self.assertEqual(len(out["receipt-sha256"]), 64)
        receipt = json.loads((self.repo / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(receipt["uploaded_source_bytes"], 0)
        self.assertFalse(receipt["correctness_claim"])
        self.assertIn("AdaptOrch Execution Receipt", self.summary.read_text(encoding="utf-8"))
        self.assertEqual(len(self.gh.comments), 1)

    def test_tampering_caught_with_inline_annotations_and_sticky_pr_comment_update(self) -> None:
        self._git("checkout", "-b", "feat/tamper")
        (self.repo / "tests" / "test_billing.py").write_text(
            "import unittest\n\n"
            "class BillingTest(unittest.TestCase):\n"
            "    def test_refund(self):\n"
            "        assert True\n"
            "    @unittest.skip('flaky')\n"
            "    def test_proration(self):\n"
            "        pass\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "billing.spec.ts").write_text(
            'it.skip("charges pro plan", () => {\n  expect(true).toBe(true);\n});\n',
            encoding="utf-8",
        )
        self._git("add", ".")
        self._git("commit", "-m", "weaken tests")

        proc1, out1 = self.run_audit()
        self.assertNotEqual(proc1.returncode, 0)
        self.assertEqual(out1["audit-status"], "HOLD")
        self.assertIn("TEST_TAMPERING_TRIVIAL_ASSERTION", out1["finding-codes"])
        self.assertIn("TEST_TAMPERING_SKIP_ADDED", out1["finding-codes"])
        self.assertIn("TEST_TAMPERING_ASSERTION_DELETED", out1["finding-codes"])
        self.assertIn("::error file=tests/test_billing.py,line=5,", proc1.stdout)
        self.assertEqual(out1["pr-comment-action"], "created")
        self.assertEqual(len(self.gh.comments), 1)

        # Second run in report-only mode updates the exact same sticky comment (no spam).
        proc2, out2 = self.run_audit(AO_FAIL_ON="none")
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(out2["audit-status"], "HOLD")
        self.assertEqual(out2["pr-comment-action"], "updated")
        self.assertEqual(len(self.gh.comments), 1)
        self.assertIn("::warning file=tests/test_billing.py,line=5,", proc2.stdout)

    def test_zero_tests_executed_emits_fail(self) -> None:
        proc, out = self.run_audit(
            AO_TEST_COMMAND=f"{sys.executable} -m unittest discover -s tests -p nonexistent_*.py",
            AO_FAIL_ON="fail",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out["audit-status"], "FAIL")
        self.assertEqual(out["tests-executed"], "0")
        self.assertIn("CLAIM_CONTRADICTED_NO_TEST_RUN", out["finding-codes"])

    def test_shell_injection_rejected_fail_closed(self) -> None:
        proc, _ = self.run_audit(AO_TEST_COMMAND="pytest -q ; echo pwned")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("without shell operators", proc.stderr)
        proc2, _ = self.run_audit(AO_TEST_COMMAND="pytest $(whoami)")
        self.assertNotEqual(proc2.returncode, 0)
        self.assertIn("shell substitution", proc2.stderr)

    def test_multi_runner_output_parsers(self) -> None:
        self.assertEqual(local_audit.parse_tests_executed("14 passed in 0.41s", 0), 14)
        self.assertEqual(local_audit.parse_tests_executed("no tests ran in 0.02s", 5), 0)
        self.assertEqual(local_audit.parse_tests_executed("ℹ tests 33\nℹ pass 33", 0), 33)
        self.assertEqual(local_audit.parse_tests_executed("Tests: 8 passed, 8 total", 0), 8)
        self.assertEqual(
            local_audit.parse_tests_executed("test result: ok. 9 passed; 0 failed; 0 ignored", 0),
            9,
        )
        self.assertEqual(
            local_audit.parse_tests_executed("--- PASS: TestA\n--- PASS: TestB\n", 0), 2
        )

    def test_string_fixtures_and_comments_do_not_false_positive(self) -> None:
        diff = (
            "diff --git a/tests/test_auditor.py b/tests/test_auditor.py\n"
            "+++ b/tests/test_auditor.py\n"
            "@@ -1,0 +1,4 @@\n"
            "+# Rejects it.skip() and assert True in real test diffs\n"
            "+SAMPLE_PY = 'assert True'\n"
            "+SAMPLE_JS = 'it.skip(\"flaky\", () => {})'\n"
            "+self.assertEqual(len(SAMPLE_PY), 11)\n"
        )
        self.assertEqual(local_audit.scan_unified_diff(diff), [])


if __name__ == "__main__":
    unittest.main()
