"""End-to-end tests for opt-in git diff, secret redaction, sticky PR comments, and IP boundary."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / "github_action" / "main.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def _load_boundary_module():
    return _load_module("boundary_checker", ROOT / "scripts" / "check_public_boundary.py")


class MockAdaptOrchAPI(ThreadingHTTPServer):
    def __init__(self) -> None:
        self.submissions: list[dict[str, object]] = []
        super().__init__(("127.0.0.1", 0), _AOHandler)


class _AOHandler(BaseHTTPRequestHandler):
    server: MockAdaptOrchAPI

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.submissions.append(body)
        self._send(201, {"run_id": "run-diff-1", "status": "QUEUED"})

    def do_GET(self) -> None:
        if self.path == "/v1/runs/run-diff-1":
            self._send(
                200,
                {
                    "run_id": "run-diff-1",
                    "status": "SUCCEEDED",
                    "result_status": "OK",
                    "evaluation_status": "COMPLETED",
                },
            )
            return
        if self.path == "/v1/runs/run-diff-1/evidence":
            self._send(200, {"run_id": "run-diff-1", "checks": [], "verification_status": "PASSED"})
            return
        self._send(404, {})

    def _send(self, code: int, payload: object) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: object) -> None:
        pass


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
        comment = {
            "id": 501 + len(self.server.comments),
            "body": body["body"],
            "user": {"login": "github-actions[bot]", "type": "Bot"},
        }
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
        self._send(404, {})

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
    (root / "src").mkdir()
    (root / "src" / "billing.py").write_text("PRICE = 19\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial commit")


class ReadOnlyWorkflowTest(unittest.TestCase):
    """Exercise the starter workflow on real diffs without HTTP fixtures or tokens."""

    GUIDE = (
        "https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action"
        "&utm_campaign=pr_checks&utm_content="
    )

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        init_git_repo(self.repo)
        self.git("checkout", "-b", "feature")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def run_guard(self, files: dict[str, str], **params: str) -> tuple[int, dict[str, str], str]:
        for path, data in files.items():
            target = self.repo / path
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text(data, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "sample pull request")
        outputs = self.root / "outputs"
        summary = self.root / "summary"
        outputs.write_text("", encoding="utf-8")
        summary.write_text("", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AO_", "GITHUB_"))}
        env.update({
            "GITHUB_WORKSPACE": str(self.repo),
            "GITHUB_OUTPUT": str(outputs),
            "GITHUB_STEP_SUMMARY": str(summary),
            "GITHUB_BASE_REF": "main",
            "GITHUB_REPOSITORY": "example/private-repo",
            "AO_COMMENT_ON_PR": "false",
            **params,
        })
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(ACTION)],
            cwd=self.repo, env=env, capture_output=True, timeout=20, check=False,
        )
        return result.returncode, parse_outputs(outputs), summary.read_text(encoding="utf-8")

    def expect_guide(self, body: str, topic: str) -> None:
        self.assertEqual(body.count("utm_campaign="), 1)
        self.assertIn(f"({self.GUIDE}{topic}#github-review)", body)

    def test_starter_is_read_only_and_matches_readme(self) -> None:
        starter = (ROOT / "examples/adaptorch-pr-guard.yml").read_text(encoding="utf-8")
        self.assertIn(f"```yaml\n{starter}```", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn("on: [pull_request]", starter)
        self.assertIn("permissions:\n  contents: read\njobs:", starter)
        self.assertIn("fetch-depth: 0", starter)
        self.assertIn("persist-credentials: false", starter)
        self.assertIn("comment-on-pr: 'false'", starter)
        self.assertRegex(starter, r"uses: dmae97/adaptorch-action@[0-9a-f]{40}\s")
        self.assertNotRegex(starter, r"api-key|secrets\.|check-command|pull_request_target")

    def test_warning_strict_gate_and_clean_rerun(self) -> None:
        code, outputs, body = self.run_guard({"src/billing.py": "PRICE = 21\n"})
        self.assertEqual(code, 0)
        self.assertEqual(outputs["pr-comment-action"], "disabled")
        self.assertEqual(outputs["pesco-mode"], "local-lite")
        self.assertIn("local-check-command=SKIP", outputs["pesco-checks"])
        self.assertIn("`REVIEW`", body)
        self.expect_guide(body, "tests")
        code, outputs, body = self.run_guard(
            {"src/billing.py": "PRICE = 23\n"}, AO_FAIL_ON_ZERO_TESTS="true",
        )
        self.assertEqual(code, 1)
        self.assertEqual(outputs["status"], "FAILED")
        self.expect_guide(body, "tests")
        code, outputs, body = self.run_guard({"tests/test_billing.py": "assert price() == 23\n"})
        self.assertEqual(code, 0)
        self.assertIn("test-coverage-touch=PASS", outputs["pesco-checks"])
        self.assertIn("`OK`", body)
        self.assertNotIn("utm_campaign", body)

    def test_sensitive_file_beats_missing_tests(self) -> None:
        code, outputs, body = self.run_guard({
            "src/billing.py": "PRICE = 21\n",
            "private/.env": "CONFIG=never-in-a-guide\n",
        })
        self.assertEqual(code, 1)
        self.assertEqual(outputs["secret-alerts"], "1")
        self.assertNotIn("never-in-a-guide", body)
        self.expect_guide(body, "secret")

    def test_failure_beats_warning(self) -> None:
        code, outputs, body = self.run_guard(
            {"src/billing.py": "PRICE = 21\n"},
            AO_CHECK_COMMAND=f'"{Path(sys.executable).as_posix()}" -c "raise SystemExit(5)"',
        )
        self.assertEqual(code, 1)
        self.assertEqual(outputs["check-exit-code"], "5")
        self.expect_guide(body, "check")

    def test_workflow_review(self) -> None:
        code, outputs, body = self.run_guard({".github/workflows/ci.yml": "name: example\n"})
        self.assertEqual(code, 0)
        self.assertEqual(outputs["ci-files"], "1")
        self.expect_guide(body, "ci")

    def test_size_gate(self) -> None:
        code, outputs, body = self.run_guard(
            {"src/billing.py": "PRICE = 21\n" * 12}, AO_MAX_PR_SIZE="S",
        )
        self.assertEqual(code, 1)
        self.assertIn("diff-scope=FAIL", outputs["pesco-checks"])
        self.expect_guide(body, "size")

    def test_missing_base_has_no_remote_result(self) -> None:
        code, _, body = self.run_guard({"README.md": "docs\n"}, AO_DIFF_BASE_REF="missing-base")
        self.assertEqual(code, 1)
        self.assertNotIn("Remote Evidence", body)
        self.assertNotIn("missing-base", body)
        self.expect_guide(body, "docs")


class GitDiffAndPRTest(unittest.TestCase):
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
        self.event.write_text(json.dumps({"pull_request": {"number": 77}}), encoding="utf-8")
        self.ao = MockAdaptOrchAPI()
        self.gh = MockGitHubAPI()
        threading.Thread(target=self.ao.serve_forever, daemon=True).start()
        threading.Thread(target=self.gh.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.ao.shutdown()
        self.ao.server_close()
        self.gh.shutdown()
        self.gh.server_close()
        self.temp.cleanup()

    def _git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def run_action(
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
            "AO_API_URL": f"http://127.0.0.1:{self.ao.server_port}",
            "AO_API_KEY": "ado_test_" + "1234567890abcdef",
            "AO_GITHUB_API_URL": f"http://127.0.0.1:{self.gh.server_port}",
            "AO_GITHUB_TOKEN": "ghs_test_token_value",
            "AO_POLL_INTERVAL": "1",
        })
        env.update(overrides)
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(ACTION)],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        return proc, parse_outputs(self.output)

    def test_git_diff_redacts_secrets_excludes_sensitive_files_and_updates_sticky_comment(
        self,
    ) -> None:
        self._git("checkout", "-b", "feat/pr-diff")
        fake_provider_secret = "sk-" + "proj-" + "abcdef1234567890abcdef1234"
        fake_pem = (
            "-----BEGIN " + "RSA PRIVATE KEY-----\n"
            "MIIBOgIBAAJBALeakTestMaterial\n"
            "-----END " + "RSA PRIVATE KEY-----"
        )
        (self.repo / "src" / "billing.py").write_text(
            f"PRICE = 39\nKEY = '{fake_provider_secret}'\nPEM = '''{fake_pem}'''\n",
            encoding="utf-8",
        )
        (self.repo / ".env").write_text("DATABASE_URL=postgres://secret\n", encoding="utf-8")
        (self.repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "update pricing")

        proc1, out1 = self.run_action(
            AO_INCLUDE_GIT_DIFF="true",
            AO_DIFF_BASE_REF="main",
            AO_VERIFICATION="required",
        )
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        self.assertEqual(out1["run-id"], "run-diff-1")
        self.assertEqual(out1["status"], "SUCCEEDED")
        self.assertEqual(out1["verification-status"], "PASSED")
        self.assertEqual(out1["diff-files"], "1")
        self.assertEqual(out1["diff-truncated"], "false")
        self.assertEqual(len(out1["diff-sha256"]), 64)
        self.assertEqual(out1["pr-comment-action"], "created")
        self.assertEqual(len(self.gh.comments), 1)

        submitted = self.ao.submissions[0]
        context = str(submitted["global_context"])
        self.assertIn("src/billing.py", context)
        self.assertIn("+PRICE = 39", context)
        self.assertIn("[REDACTED]", context)
        self.assertNotIn(fake_provider_secret, context)
        self.assertNotIn("MIIBOgIBAAJBALeakTestMaterial", context)
        self.assertNotIn("DATABASE_URL", context)
        self.assertNotIn("lockfileVersion", context)

        # Second run updates the same sticky comment without duplicating PR noise.
        proc2, out2 = self.run_action(
            AO_INCLUDE_GIT_DIFF="true",
            AO_DIFF_BASE_REF="main",
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(out2["pr-comment-action"], "updated")
        self.assertEqual(len(self.gh.comments), 1)

    def test_git_diff_truncation_and_path_filtering(self) -> None:
        self._git("checkout", "-b", "feat/large-diff")
        (self.repo / "src" / "billing.py").write_text(
            "".join(f"LINE_{idx} = 'payload_value_{idx}'\n" for idx in range(120)),
            encoding="utf-8",
        )
        (self.repo / "docs_note.txt").write_text("ignored by diff-paths\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "large change")

        proc, out = self.run_action(
            AO_INCLUDE_GIT_DIFF="true",
            AO_DIFF_BASE_REF="main",
            AO_DIFF_PATHS="src/",
            AO_DIFF_MAX_BYTES="1024",
            AO_COMMENT_ON_PR="false",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["diff-files"], "1")
        self.assertEqual(out["diff-truncated"], "true")
        self.assertEqual(out["pr-comment-action"], "disabled")
        self.assertLessEqual(int(out["diff-bytes"]), 1024)
        context = str(self.ao.submissions[-1]["global_context"])
        self.assertNotIn("docs_note.txt", context)
        self.assertIn("[diff truncated at 1024 bytes]", context)

    def test_unsafe_git_inputs_and_resume_combination_fail_closed(self) -> None:
        proc1, _ = self.run_action(
            AO_INCLUDE_GIT_DIFF="true",
            AO_DIFF_BASE_REF="--output=/tmp/pwn",
        )
        self.assertNotEqual(proc1.returncode, 0)
        self.assertIn("diff-base-ref", proc1.stderr)

        proc2, _ = self.run_action(
            AO_INCLUDE_GIT_DIFF="true",
            AO_DIFF_PATHS="../outside",
        )
        self.assertNotEqual(proc2.returncode, 0)
        self.assertIn("diff-paths", proc2.stderr)

        proc3, _ = self.run_action(
            AO_INCLUDE_GIT_DIFF="true",
            AO_RESUME_RUN_ID="run-123",
        )
        self.assertNotEqual(proc3.returncode, 0)
        self.assertIn("resume-run-id", proc3.stderr)
        self.assertEqual(len(self.ao.submissions), 0)

    def test_anti_reversing_boundary_blocks_ip_leaks_and_binaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / "github_action").mkdir()
            leaked_symbol = "pareto_" + "raw_weight"
            (fake_root / "github_action" / "main.py").write_text(
                f"SECRET_FORMULA = '{leaked_symbol}'\n",
                encoding="utf-8",
            )
            (fake_root / "core.so").write_bytes(b"\x7fELF")
            boundary = _load_boundary_module()
            errors = boundary.inspect_tree(fake_root)
            self.assertTrue(
                any("anti-reversing violation" in item for item in errors),
                errors,
            )
            self.assertTrue(
                any("forbidden binary or compiled artifact" in item for item in errors),
                errors,
            )

    def test_zero_api_key_pr_diff_guard_summary_and_check_command(self) -> None:
        self._git("checkout", "-b", "feat/no-key-clean")
        (self.repo / "src" / "billing.py").write_text("PRICE = 29\n", encoding="utf-8")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_billing.py").write_text(
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertEqual(29, 29)\n",
            encoding="utf-8",
        )
        self._git("add", ".")
        self._git("commit", "-m", "clean change with tests")

        proc, out = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
            AO_CHECK_COMMAND=f"{Path(sys.executable).as_posix()} -m unittest discover -s tests -q",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["status"], "SUCCEEDED")
        self.assertEqual(out["pr-size"], "XS")
        self.assertEqual(out["diff-files"], "2")
        self.assertEqual(out["test-files"], "1")
        self.assertEqual(out["secret-alerts"], "0")
        self.assertEqual(out["check-exit-code"], "0")
        self.assertEqual(out["pr-comment-action"], "created")
        self.assertEqual(len(self.ao.submissions), 0)
        self.assertEqual(len(self.gh.comments), 1)
        self.assertIn("AdaptOrch PESCO-LITE", str(self.gh.comments[0]["body"]))
        self.assertIn("PR Diff Guard", str(self.gh.comments[0]["body"]))
        self.assertEqual(out["pesco-mode"], "local-lite")
        self.assertEqual(out["pesco-topology"], "SINGLE_PASS")
        self.assertEqual(out["pesco-risk"], "LOW")
        self.assertIn("secret-hygiene=PASS", out["pesco-checks"])
        self.assertIn("local-check-command=PASS", out["pesco-checks"])
        self.assertNotIn("utm_campaign", str(self.gh.comments[0]["body"]))
        self.assertNotIn("adaptorch audit", self.summary.read_text(encoding="utf-8"))

    def test_zero_api_key_pr_diff_guard_blocks_leaked_secret_without_printing_value(self) -> None:
        self._git("checkout", "-b", "feat/no-key-secret")
        leaked = "sk-" + "proj-" + "secretvalue1234567890abcdef"
        (self.repo / "src" / "billing.py").write_text(
            f"PRICE = 19\nLEAK = '{leaked}'\n",
            encoding="utf-8",
        )
        self._git("add", ".")
        self._git("commit", "-m", "accidental leak")

        proc, out = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
            AO_FAIL_ON_SECRETS="true",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out["status"], "FAILED")
        self.assertEqual(out["secret-alerts"], "1")
        self.assertIn("::error file=src/billing.py,line=2,", proc.stdout)
        self.assertNotIn(leaked, proc.stdout + proc.stderr + self.summary.read_text(encoding="utf-8"))
        self.assertEqual(len(self.ao.submissions), 0)

    def test_added_lines_that_look_like_headers_or_line_breaks_are_scanned(self) -> None:
        self._git("checkout", "-b", "feat/tricky-lines")
        leaked = "sk-" + "proj-" + "secretvalue1234567890abcdef"
        tricky = [
            f"++ {leaked}",
            f"++{leaked}",
            f"a = 1\r{leaked}",
            f"\x0c{leaked}",
            f"\u2028{leaked}",
            f"Subproject commit {leaked}",
        ]
        text = "\n".join(["PRICE = 19", *tricky, ""])
        (self.repo / "src" / "billing.py").write_bytes(text.encode("utf-8"))
        self._git("commit", "-am", "accidental leaks")

        proc, out = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
            AO_COMMENT_ON_PR="false",
            AO_SARIF_FILE="guard.sarif",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out["diff-files"], "1")
        self.assertEqual(out["secret-alerts"], str(len(tricky)))
        for line_number in range(2, 2 + len(tricky)):
            self.assertIn(f"::error file=src/billing.py,line={line_number},", proc.stdout)
        written = self.summary.read_text(encoding="utf-8")
        written += (self.repo / "guard.sarif").read_text(encoding="utf-8")
        self.assertNotIn(leaked, proc.stdout + proc.stderr + written)

    def test_deleted_comment_is_not_read_as_a_file_name(self) -> None:
        query = self.repo / "src" / "report.sql"
        query.write_text("-- old totals\n-- .env\nSELECT 1;\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "add a query")
        self._git("checkout", "-b", "feat/remove-comments")
        query.write_text("SELECT 1;\n", encoding="utf-8")
        self._git("commit", "-am", "remove comments")

        proc, out = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["secret-alerts"], "0")
        self.assertIn("| `src/report.sql` | `+0` | `-2` |", self.summary.read_text(encoding="utf-8"))

    def test_line_number_is_right_when_the_old_file_had_no_final_newline(self) -> None:
        target = self.repo / "src" / "billing.py"
        target.write_text("PRICE = 19", encoding="utf-8")
        self._git("commit", "-am", "drop the final newline")
        self._git("checkout", "-b", "feat/no-final-newline")
        target.write_text("LEAK = 'sk-" + "proj-" + "secretvalue1234567890abcdef'\n", encoding="utf-8")
        self._git("commit", "-am", "accidental leak")

        proc, _ = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertIn("::error file=src/billing.py,line=1,", proc.stdout)

    def test_files_in_a_top_level_folder_named_a_or_b_are_counted_once(self) -> None:
        self._git("checkout", "-b", "feat/folder-names")
        for folder in ("a", "b"):
            (self.repo / folder).mkdir()
            (self.repo / folder / "x.py").write_text("X = 1\nY = 2\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "two files")

        proc, out = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((out["diff-files"], out["additions"]), ("2", "4"))
        written = self.summary.read_text(encoding="utf-8")
        for name in ("a/x.py", "b/x.py"):
            self.assertIn(f"| `{name}` | `+2` | `-0` |", written)

    def test_check_command_timeout_stops_a_quiet_command(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        python = Path(sys.executable).as_posix()
        wait = "import time; time.sleep(8)"
        commands = {
            "no output": wait,
            "some output": f"print(1, flush=True); {wait}",
            "child holds the output": (
                f"import subprocess, sys; subprocess.run([sys.executable, '-c', '{wait}'])"
            ),
        }
        for name, code in commands.items():
            with self.subTest(name):
                started = time.monotonic()
                outcome = git_diff.run_check_command(
                    self.repo, f'{python} -c "{code}"', timeout_seconds=1
                )
                self.assertLess(time.monotonic() - started, 7)
                self.assertEqual(outcome.exit_code, 124)

    def test_a_file_moved_inside_a_folder_named_a_is_counted_once(self) -> None:
        (self.repo / "a").mkdir()
        (self.repo / "a" / "x.py").write_text("X = 1\nY = 2\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "base file")
        self._git("checkout", "-b", "feat/move")
        self._git("mv", "a/x.py", "a/y.py")
        self._git("commit", "-m", "move")

        proc, out = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["additions"], "0")
        self.assertNotIn("| `y.py` |", self.summary.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "needs a symbolic link")
    def test_a_test_file_replaced_by_a_symbolic_link_keeps_its_removed_lines(self) -> None:
        (self.repo / "tests").mkdir(exist_ok=True)
        (self.repo / "tests" / "test_app.py").write_text("def test_app():\n    assert True\n" * 20, encoding="utf-8")
        (self.repo / "app.py").write_text("X = 1\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "base file")
        self._git("checkout", "-b", "feat/link")
        (self.repo / "tests" / "test_app.py").unlink()
        (self.repo / "tests" / "test_app.py").symlink_to("../app.py")
        (self.repo / "app.py").write_text("X = 1\nY = 2\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "link")

        proc, out = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((out["additions"], out["deletions"]), ("2", "40"))
        self.assertIn("net -39 test line(s) removed", self.summary.read_text(encoding="utf-8"))

    def test_check_command_timeout_stops_the_child_process_too(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        (self.repo / "beat.py").write_text(
            "import pathlib, time\nfor n in range(80):\n    pathlib.Path('beat').write_text(str(n))\n    time.sleep(0.1)\n",
            encoding="utf-8",
        )
        code = "import subprocess, sys; subprocess.run([sys.executable, 'beat.py'])"
        outcome = git_diff.run_check_command(
            self.repo, f'{Path(sys.executable).as_posix()} -c "{code}"', timeout_seconds=1
        )
        self.assertEqual(outcome.exit_code, 124)
        last = (self.repo / "beat").read_text(encoding="utf-8")
        time.sleep(0.5)
        self.assertEqual((self.repo / "beat").read_text(encoding="utf-8"), last)

    def test_a_process_left_running_does_not_change_the_exit_code(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        git_diff.CHECK_OUTPUT_GRACE_SECONDS = 1
        (self.repo / "leave.py").write_text(
            "import subprocess, sys, tempfile\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'], cwd=tempfile.gettempdir())\n"
            "sys.exit(int(sys.argv[1]))\n",
            encoding="utf-8",
        )
        for expected in (0, 3):
            with self.subTest(expected):
                started = time.monotonic()
                outcome = git_diff.run_check_command(
                    self.repo, f"{Path(sys.executable).as_posix()} leave.py {expected}", timeout_seconds=6
                )
                self.assertEqual(outcome.exit_code, expected)
                self.assertLess(time.monotonic() - started, 5)

    def test_output_is_hashed_when_a_process_in_its_own_session_holds_it(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        git_diff.CHECK_OUTPUT_GRACE_SECONDS = 1
        (self.repo / "leave.py").write_text(
            "import subprocess, sys, tempfile\n"
            "sys.stdout.buffer.write(b'done')\n"
            "sys.stdout.flush()\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'],"
            " cwd=tempfile.gettempdir(), start_new_session=True)\n",
            encoding="utf-8",
        )
        outcome = git_diff.run_check_command(
            self.repo, f"{Path(sys.executable).as_posix()} leave.py", timeout_seconds=6
        )
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.stdout_sha256, hashlib.sha256(b"done").hexdigest())

    def test_git_prefix_settings_do_not_change_the_paths(self) -> None:
        # Git 2.45 and later read these two settings. Older versions ignore them.
        self._git("config", "diff.srcPrefix", "old/")
        self._git("config", "diff.dstPrefix", "new/")
        self._git("checkout", "-b", "feat/prefix")
        (self.repo / "src" / "billing.py").write_text("PRICE = 21\n", encoding="utf-8")
        (self.repo / "src" / "extra.py").write_text("X = 1\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "two files")

        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        bundle = git_diff.collect_git_diff(self.repo, base_ref="main", max_bytes=100_000)
        self.assertEqual(bundle.changed_files, 2)
        self.assertIn("- src/billing.py (+1/-1)", bundle.stat_text)
        self.assertIn("- src/extra.py (+1/-0)", bundle.stat_text)

    def test_a_git_call_that_takes_too_long_gives_a_reason(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        slow = subprocess.TimeoutExpired("git", 30)
        for call in (git_diff._run_git, git_diff._run_git_bytes):
            with self.subTest(call.__name__), mock.patch.object(subprocess, "run", side_effect=slow):
                with self.assertRaisesRegex(ValueError, "git diff did not finish within 30 seconds"):
                    call(self.repo, ["diff"])

    def test_a_long_line_of_database_addresses_is_scanned_quickly(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        rule = dict(git_diff.CREDENTIAL_RULES)["db-uri-password"]
        self.assertTrue(rule.search(f"postgres://app:{'x' * 1500}@db/app"))
        started = time.monotonic()
        self.assertIsNone(rule.search("redis://a:" * 20_000))
        self.assertLess(time.monotonic() - started, 8)

    def test_the_last_line_of_a_file_with_windows_line_ends_loses_its_carriage_return_too(self) -> None:
        target = self.repo / "src" / "billing.py"
        target.write_bytes(b"A = 1\r\nB = 2\r\n")
        self._git("-c", "core.autocrlf=false", "commit", "-am", "windows line ends")
        self._git("checkout", "-b", "feat/last-line")
        target.write_bytes(b"A = 1\r\nB = 3\r\n")
        self._git("-c", "core.autocrlf=false", "commit", "-am", "edit the last line")

        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        bundle = git_diff.collect_git_diff(self.repo, base_ref="main", max_bytes=100_000)
        self.assertIn("+B = 3", bundle.diff_text)
        self.assertNotIn("\r", bundle.diff_text)

    def test_rules_see_the_whole_path_in_a_top_level_folder_named_a(self) -> None:
        self._git("checkout", "-b", "feat/folder-a")
        for name in ("a/docs/tool.py", "a/gen.py"):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text("X = 1\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "two source files")

        proc, out = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("2 source file(s) changed with 0 test files touched", self.summary.read_text(encoding="utf-8"))

        proc, out = self.run_action(
            AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false", AO_DIFF_EXCLUDE="a/*"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((out["diff-files"], out["additions"]), ("0", "0"))

    def test_a_binary_file_in_a_folder_with_a_space_is_counted_once(self) -> None:
        self._git("checkout", "-b", "feat/binary")
        (self.repo / "a b").mkdir()
        (self.repo / "a b" / "logo 1.bin").write_bytes(b"\x00\x01")
        (self.repo / "a b" / "empty file").touch()
        self._git("add", ".")
        self._git("commit", "-m", "binary and empty file")

        proc, out = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["diff-files"], "2")
        written = self.summary.read_text(encoding="utf-8")
        for name in ("a b/logo 1.bin", "a b/empty file"):
            self.assertIn(f"| `{name}` |", written)

    @unittest.skipIf(os.name == "nt", "Windows does not allow these file names")
    def test_unusual_file_names_are_counted_once(self) -> None:
        self._git("checkout", "-b", "feat/names")
        names = ["notes ", " lead", "bell\a", "back\b", "tab\there", "vt\v", "ff\f", 'say "hi"', "back\\slash", "caf\u00e9 b/x"]
        for name in names:
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text("X = 1\nY = 2\n", encoding="utf-8")
            (self.repo / f"{name}.bin").write_bytes(b"\x00\x01")
        self._git("add", ".")
        self._git("commit", "-m", "unusual names")

        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        bundle = git_diff.collect_git_diff(self.repo, base_ref="main", max_bytes=100_000)
        self.assertEqual((bundle.changed_files, bundle.additions), (2 * len(names), 2 * len(names)))
        for name in names:
            self.assertIn(f"- {name} (+2/-0)", bundle.stat_text)
            self.assertIn(f"- {name}.bin (+0/-0)", bundle.stat_text)

    def test_zero_api_key_rejects_shell_injection_in_check_command(self) -> None:
        proc, _ = self.run_action(
            AO_API_KEY="",
            AO_CHECK_COMMAND="pytest -q ; echo pwned",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("without shell operators", proc.stderr)

    def test_guide_tracks_test_warnings_and_failures_in_one_sticky_comment(self) -> None:
        self._git("checkout", "-b", "feat/zero-test-bridge")
        (self.repo / "src" / "billing.py").write_text("PRICE = 49\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "edit source without tests")

        proc, out = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["test-files"], "0")
        body = str(self.gh.comments[-1]["body"])
        self.assertIn("utm_campaign=pr_checks&utm_content=tests", body)
        self.assertIn("cannot tell if assertions were weakened", body)
        self.assertIn("run a focused regression test", body)
        self.assertEqual(body.count("utm_campaign="), 1)
        self.assertEqual(out["pesco-topology"], "SEQUENTIAL_CHECKLIST")
        self.assertEqual(out["pesco-risk"], "MEDIUM")
        self.assertIn("test-coverage-touch=WARN", out["pesco-checks"])

        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_price.py").write_text("assert 49 > 0\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "add test file")
        failed, result = self.run_action(
            AO_API_KEY="", AO_DIFF_BASE_REF="main",
            AO_CHECK_COMMAND=f'{Path(sys.executable).as_posix()} -c "raise SystemExit(5)"',
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("local-check-command=FAIL", result["pesco-checks"])
        self.assertIn("utm_campaign=pr_checks&utm_content=check", str(self.gh.comments[0]["body"]))

        clean, result = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main")
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual(result["pr-comment-action"], "updated")
        self.assertEqual(len(self.gh.comments), 1)
        self.assertNotIn("utm_campaign", str(self.gh.comments[0]["body"]))
        self.assertEqual(len(self.ao.submissions), 0)

    def test_pesco_lite_parallel_module_split_and_max_pr_size_gate(self) -> None:
        self._git("checkout", "-b", "feat/multi-module-pesco")
        for mod in ("auth", "billing", "payments"):
            mod_dir = self.repo / "src" / mod
            mod_dir.mkdir(parents=True, exist_ok=True)
            (mod_dir / "service.py").write_text(f"MOD = '{mod}'\n", encoding="utf-8")
        (self.repo / "tests").mkdir(exist_ok=True)
        (self.repo / "tests" / "test_mods.py").write_text("assert 1 == 1\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "touch 3 modules with tests")

        proc, out = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
            AO_COMMENT_ON_PR="false",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["pesco-mode"], "local-lite")
        self.assertEqual(out["pesco-topology"], "PARALLEL_MODULE_SPLIT")
        self.assertEqual(out["pesco-risk"], "MEDIUM")
        self.assertIn("module-blast-radius=WARN", out["pesco-checks"])

        # Oversized diff (>300 lines -> L) blocked when max-pr-size=L.
        (self.repo / "src" / "billing" / "big.py").write_text(
            "".join(f"X_{i} = {i}\n" for i in range(320)),
            encoding="utf-8",
        )
        self._git("add", ".")
        self._git("commit", "-m", "large diff")

        proc_big, out_big = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
            AO_MAX_PR_SIZE="L",
            AO_COMMENT_ON_PR="false",
        )
        self.assertNotEqual(proc_big.returncode, 0)
        self.assertEqual(out_big["status"], "FAILED")
        self.assertEqual(out_big["pr-size"], "L")
        self.assertEqual(out_big["pesco-topology"], "ESCALATE_GUARD")
        self.assertEqual(out_big["pesco-risk"], "BLOCKED")
        self.assertIn("diff-scope=FAIL", out_big["pesco-checks"])
        self.assertNotIn("adaptorch audit", self.summary.read_text(encoding="utf-8"))

    def test_sarif_receipt_env_isolation_and_docs_only_classification(self) -> None:
        self._git("checkout", "-b", "feat/docs-and-artifacts")
        (self.repo / "README.md").write_text("# Updated docs\n", encoding="utf-8")
        self._git("add", "README.md")
        self._git("commit", "-m", "docs only update")

        proc, out = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
            AO_COMMENT_ON_PR="false",
            AO_SARIF_FILE="guard.sarif",
            AO_RECEIPT_FILE="guard-receipt.json",
            AO_CHECK_COMMAND=(
                f'{Path(sys.executable).as_posix()} -B -c '
                '"import os, sys; sys.exit(1 if os.environ.get(\'AO_GITHUB_TOKEN\') else 0)"'
            ),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out["pesco-topology"], "SINGLE_PASS")
        self.assertEqual(out["pesco-risk"], "LOW")
        self.assertEqual(len(out["sarif-sha256"]), 64)
        self.assertEqual(len(out["receipt-sha256"]), 64)
        sarif_doc = json.loads((self.repo / "guard.sarif").read_text(encoding="utf-8"))
        self.assertEqual(sarif_doc["version"], "2.1.0")
        receipt_doc = json.loads((self.repo / "guard-receipt.json").read_text(encoding="utf-8"))
        self.assertTrue(receipt_doc["zero_source"])
        self.assertTrue(receipt_doc["zero_byok"])
        self.assertFalse(receipt_doc["is_correctness_proof"])
        self.assertEqual(receipt_doc["receipt_sha256"], out["receipt-sha256"])

    def test_spaces_unicode_sensitive_and_non_bot_sticky_comment_isolation(self) -> None:
        self.gh.comments.append({
            "id": 999,
            "body": "<!-- adaptorch-action-report -->\nfake fork user marker",
            "user": {"login": "fork-attacker", "type": "User"},
        })
        self._git("checkout", "-b", "feat/spaces-unicode-env")
        space_dir = self.repo / "dir with space"
        space_dir.mkdir()
        (space_dir / ".env").write_text("PROD_SECRET=topsecretvalue9999\n", encoding="utf-8")
        uni_dir = self.repo / "한글디렉토리"
        uni_dir.mkdir()
        (uni_dir / ".env").write_text("UNI_SECRET=unicodesecretvalue9999\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "add sensitive env files")

        proc, out = self.run_action(
            AO_API_KEY="",
            AO_DIFF_BASE_REF="main",
            AO_FAIL_ON_SECRETS="true",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out["secret-alerts"], "2")
        self.assertEqual(out["pr-comment-action"], "created")
        self.assertEqual(len(self.gh.comments), 2)
        self.assertNotIn("topsecretvalue9999", self.summary.read_text(encoding="utf-8"))
        self.assertNotIn("unicodesecretvalue9999", self.summary.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
