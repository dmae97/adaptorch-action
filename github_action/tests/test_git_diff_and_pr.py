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
        if files:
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

    @unittest.skipIf(os.name == "nt", "Windows has no such file mode")
    def test_a_check_command_that_cannot_start_leaves_a_report(self) -> None:
        code, outputs, body = self.run_guard(
            {"scripts/test.sh": "echo\n", ".env": "A=1\n"}, AO_CHECK_COMMAND="./scripts/test.sh",
        )
        self.assertEqual(code, 1)
        self.assertEqual((outputs["check-exit-code"], outputs["secret-alerts"]), ("126", "1"))
        self.assertIn("Exited with code 126", body)

    def test_removed_test_lines_are_named_in_the_advice(self) -> None:
        self.git("checkout", "main")
        self.run_guard({"tests/test_billing.py": "assert price() == 19\nassert price() > 0\n"})
        self.git("checkout", "-B", "feature")
        code, outputs, _ = self.run_guard({
            "src/billing.py": "PRICE = 21\n", "tests/test_billing.py": "assert price() > 0\n",
        })
        self.assertEqual(code, 0)
        self.assertIn("test-coverage-touch=WARN", outputs["pesco-checks"])
        self.assertIn("Net -1 test line(s)", outputs["pesco-reason"])

    def test_report_says_when_only_some_paths_were_scanned(self) -> None:
        _, _, body = self.run_guard({"src/billing.py": "PRICE = 21\n", "deploy/run.sh": "echo\n"})
        self.assertIn("Full base-to-HEAD diff scanned", body)
        for paths, count in (("src", 1), ("no-such-folder", 0)):
            with self.subTest(paths):
                _, outputs, body = self.run_guard({"src/billing.py": f"PRICE = 3{count}\n"}, AO_DIFF_PATHS=paths)
                self.assertEqual(outputs["diff-files"], str(count))
                self.assertIn(f"Only the paths in diff-paths scanned ({count} changed file(s))", body)
                self.assertNotIn("Full base-to-HEAD", body)

    def test_report_says_so_too_when_the_clone_is_shallow(self) -> None:
        (self.repo / "src" / "logo.bin").write_bytes(b"\x00\x01")
        self.run_guard({"src/billing.py": "PRICE = 21\n"})
        shallow = self.root / "shallow"
        self.git("clone", "--quiet", "--depth", "1", self.repo.as_uri(), str(shallow))
        self.repo = shallow
        _, _, body = self.run_guard({}, AO_DIFF_PATHS="src")
        self.assertIn(
            "shallow clone (use actions/checkout fetch-depth: 0); only the paths in diff-paths scanned "
            "(2 changed file(s)); 1 binary file(s) not read", body,
        )

    def test_a_run_without_a_base_says_that_it_read_only_the_last_commit(self) -> None:
        # A merge queue names its base in the event. A manual run has none.
        self.run_guard({"settings.txt": "token = " + "ghp_" + "a1B2" * 9 + "\n"})
        code, outputs, body = self.run_guard({"README.md": "docs\n"}, GITHUB_BASE_REF="")
        self.assertEqual((code, outputs["diff-files"]), (0, "1"))
        self.assertIn("Only the changes since HEAD~1 scanned", body)
        self.assertNotIn("Full base-to-HEAD", body)
        _, _, body = self.run_guard({}, GITHUB_BASE_REF="", AO_DIFF_PATHS="README.md")
        self.assertIn("Only the paths in diff-paths scanned (1 changed file(s)); only the changes since HEAD~1 scanned", body)
        base = subprocess.run(["git", "rev-parse", "main"], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        event = self.root / "event.json"
        event.write_text(json.dumps({"merge_group": {"base_sha": base}}), encoding="utf-8")
        code, outputs, body = self.run_guard({}, GITHUB_BASE_REF="", GITHUB_EVENT_PATH=str(event))
        self.assertEqual((code, outputs["diff-files"], outputs["secret-alerts"]), (1, "2", "1"))
        self.assertIn("Full base-to-HEAD diff scanned", body)

    def test_report_counts_the_binary_files_that_were_not_read(self) -> None:
        # Git takes UTF-16 text for a binary file, so no rule sees its lines.
        (self.repo / "settings.txt").write_bytes("A = 1\n".encode("utf-16"))
        code, outputs, body = self.run_guard({"src/billing.py": "PRICE = 21\n"})
        self.assertEqual((code, outputs["binary-files"]), (0, "1"))
        self.assertIn("Full base-to-HEAD diff scanned; 1 binary file(s) not read", body)

    def test_a_file_that_is_only_named_tests_counts_as_a_test(self) -> None:
        # Django creates shop/tests.py. A small npm package has test.js next to index.js.
        for number, (source, test) in enumerate((("shop/models.py", "shop/tests.py"), ("index.js", "test.js"), ("lib/a.ts", "lib/test.ts")), 1):
            with self.subTest(test):
                code, outputs, _ = self.run_guard({source: "A = 1\n", test: "B = 1\nC = 1\n"}, AO_FAIL_ON_ZERO_TESTS="true")
                self.assertEqual((code, outputs["test-files"]), (0, str(number)))
        # The page of an app about exams, and a command that runs tests, are source.
        for name in ("contest.js", "latest.py", "tests.toml", "models/Test.js", "commands/test.py"):
            with self.subTest(name):
                self.assertEqual(self.run_guard({name: "A = 1\n"})[1]["test-files"], "3")

    def test_workflow_review(self) -> None:
        for name in ("workflows/ci.yml", "workflows/secrets-scan.yml", "actions/load-secrets/action.yml"):
            with self.subTest(name):
                code, outputs, body = self.run_guard({f".github/{name}": "name: example\n"})
                self.assertEqual(code, 0)
                self.assertIn(name, body)
                self.expect_guide(body, "ci")
        self.assertEqual(outputs["ci-files"], "3")
        self.assertEqual(self.run_guard({"config/secrets.yml": "a: 1\n"})[1]["secret-alerts"], "1")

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
        self.assertIn("1 source file(s) changed with 0 test files touched", written)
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

    def test_git_settings_do_not_change_the_result(self) -> None:
        def link(commit: str) -> None:  # a submodule entry without a checked-out submodule
            self._git("update-index", "--add", "--cacheinfo", f"160000,{commit * 40},vendor/lib")

        token = "ghp_" + "a1B2" * 9
        (self.repo / "src" / "old.py").write_text(f"KEY = '{token}'\n" + "X = 1\n" * 30, encoding="utf-8")
        for name in ("one", "two"):
            (self.repo / "src" / f"{name}.py").write_text(f"KEY = '{token}'\n" + f"{name} = 1\n" * 30, encoding="utf-8")
        self._git("add", ".")
        link("1")
        self._git("commit", "-m", "a file and a submodule")
        self._git("checkout", "-b", "feat/settings")
        self._git("mv", "src/old.py", "src/new.py")
        for name in ("one", "two"):
            self._git("mv", f"src/{name}.py", f"src/{name}_moved.py")
            with (self.repo / "src" / f"{name}_moved.py").open("a", encoding="utf-8") as file:
                file.write("Y = 2\n")
        self._git("add", ".")
        link("2")
        self._git("commit", "-m", "move the file and update the submodule")

        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        expected = git_diff.collect_git_diff(self.repo, base_ref="main")
        self.assertEqual((expected.submodule_files, expected.total_secret_alerts), (1, 0))
        for name, value in (
            ("diff.submodule", "log"), ("diff.submodule", "diff"), ("diff.renames", "false"), ("diff.renames", "copies"),
            ("diff.renameLimit", "1"),
        ):
            with self.subTest(f"{name}={value}"):
                self._git("config", name, value)
                self.assertEqual(git_diff.collect_git_diff(self.repo, base_ref="main"), expected)
                self._git("config", "--unset", name)

    def test_the_first_commit_is_read_whatever_the_log_settings_are(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        with mock.patch.dict(os.environ, {"GITHUB_BASE_REF": "", "GITHUB_EVENT_PATH": ""}):
            self.assertEqual(git_diff.collect_git_diff(self.repo).changed_files, 1)
            self._git("config", "log.showRoot", "false")
            self.assertEqual(git_diff.collect_git_diff(self.repo).changed_files, 1)

    @unittest.skipIf(os.name == "nt", "the stand-in for gpg is a shell script")
    def test_a_signed_commit_is_read_whatever_the_log_settings_are(self) -> None:
        gpg = self.root / "gpg"
        gpg.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "*--verify*) echo 'gpg: Signature made today' >&2; echo '[GNUPG:] GOODSIG 1 Test' ;;\n"
            "*) cat >/dev/null; { echo; echo '[GNUPG:] SIG_CREATED D'; } >&2; echo '-----BEGIN PGP SIGNATURE-----' ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        gpg.chmod(0o755)
        self._git("config", "gpg.format", "openpgp")
        self._git("config", "gpg.program", str(gpg))
        self._git("commit", "--amend", "-S", "-m", "a signed commit")
        self._git("config", "log.showSignature", "true")
        shown = subprocess.run(["git", "show", "--format="], cwd=self.repo, capture_output=True, check=True)
        self.assertIn(b"Signature made", shown.stdout)

        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        with mock.patch.dict(os.environ, {"GITHUB_BASE_REF": "", "GITHUB_EVENT_PATH": ""}):
            self.assertEqual(git_diff.collect_git_diff(self.repo).changed_files, 1)

    def test_a_git_call_that_takes_too_long_gives_a_reason(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        slow = subprocess.TimeoutExpired("git", 30)
        for call in (git_diff._run_git, git_diff._run_git_bytes):
            for name, args in (("diff", ["diff"]), ("show", [*git_diff.GIT_SHOW_ARGS, "HEAD"])):
                with self.subTest(call=call.__name__, name=name), mock.patch.object(subprocess, "run", side_effect=slow):
                    with self.assertRaisesRegex(ValueError, f"git {name} did not finish within 30 seconds; narrow"):
                        call(self.repo, args)

    def test_a_key_next_to_korean_or_chinese_text_is_found_and_redacted(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        body = "a1B2" * 9
        keys = {
            "api-key-sk": f"sk-{body}", "github-token": f"ghp_{body}", "adaptorch-token": f"ado_live_{body}",
            "aws-access-key": "AKIA" + "Z9" * 8, "google-api-key": f"AIza{body}", "slack-token": f"xoxb-{body}",
            "stripe-key": f"sk_live_{body}", "groq-api-key": f"gsk_{body}", "hf-token": f"hf_{body}",
            "npm-token": f"npm_{body}", "pypi-token": f"pypi-{body}", "gitlab-token": f"glpat-{body}",
            "db-uri-password": f"postgres://app:{body}@db/app",
            "stripe-webhook-secret": f"whsec_{body}", "supabase-token": "sbp_" + "a1b2" * 10,
            "digitalocean-token": "dop_v1_" + "a1b2" * 16, "xai-api-key": f"xai-{body}",
            "sendgrid-api-key": f"SG.{body}.{body}",
        }
        rules = dict(git_diff.CREDENTIAL_RULES)
        self.assertEqual(set(rules) - set(keys), {"private-key-header"})
        for rule, key in keys.items():
            for text in (f"키{key}입니다", f"密钥{key}。", f"키는 {key} 입니다"):
                with self.subTest(rule=rule, text=text[:2]):
                    self.assertTrue(rules[rule].search(text))
                    self.assertNotIn(body if body in key else key, git_diff.redact_secrets(text, ()))
        for text in ("\ube44\ubc00\ubc88\ud638password=hunter2hunter2", "\ud5e4\ub354Authorization: Bearer hunter2hunter2"):
            with self.subTest(text):
                self.assertNotIn("hunter2", git_diff.redact_secrets(text, ()))

    def test_an_address_that_only_names_a_variable_holds_no_password(self) -> None:
        rule = dict(_load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py").CREDENTIAL_RULES)["db-uri-password"]
        for text in (
            "postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@db:5432/${POSTGRES_DB}",
            "postgresql://{self.DB_USER}:{self.DB_PASSWORD}@{self.DB_HOST}/{self.DB_NAME}",
            "postgres://postgres:${{secrets.PG_PASSWORD}}@localhost/app",
            "postgres://app:{{db-password}}@db/app",
            "mysql://${user}:${encodeURIComponent(process.env.DB_PASSWORD)}@db/app",
            "mongodb+srv://<username>:<password>@cluster0.example.mongodb.net/",
            "postgresql://postgres:[YOUR-PASSWORD]@db.example.com:5432/postgres",
            "postgres://$DB_USER:$DB_PASSWORD2@$DB_HOST/app",
            "mysql://$user:$password@$host/app",
            "postgres://app:$(DB_PASSWORD)@db/app",
            "mysql://app:#{db_password}@db/app",
            "postgresql://%(user)s:%(password)s@%(host)s/app",
            "redis://app:********@cache/0",
            "postgres://${process.env.DB_USER!}:${process.env.DB_PASSWORD!}@${process.env.DB_HOST!}/app",
            'postgres://app:${process.env["DB_PASSWORD"]}@db/app',
            "mysql://app:${config?.db?.password}@db/app",
            "postgres://app:${env:DB_PASSWORD}@db/app",
            "postgres://app:${ssm:/prod/db-password}@db/app",
            "postgres://app:$env:DB_PASSWORD@db/app",
            "postgres://%DB_USER%:%DB_PASSWORD%@db/app",
            "postgresql://USER:PASSWORD@HOST:PORT/DATABASE",
            "mysql://app:YOUR_PASSWORD@db/app",
            "redis://localhost:" + "6379/0\u3000\u304a\u554f\u3044\u5408\u308f\u305badmin@example.com",
        ):
            with self.subTest(text):
                self.assertIsNone(rule.search(text))
        for password in (
            "hunter2hunter2", "$ecretP4ssw0rd", "abc{def}ghij", "{abc}defghij", "${PW:-hunter22pass}", "${PW-hunter22pass}",
            "${PW?hunter22pass}", "${PW:?hunter22pass}", "${env:-hunter22pass}", "%3Chunter22%3E", "%Hunter22pass%", "$env:PW!hunter22",
            "$(x)hunter22", "<abc>defghi", "[abc]defghi", "********a", "%(x)s%(y)s!", 'Xk9"mP2vL8nQ', '"hunter2!hunter2"',
            "<hunter2hunter2>", "[hunter2hunter2]", "{os.getenv('PW','hunter2hunter2')}", "{{pw|default('hunter2hunter2')}}",
            "password", "mypassword", "PASSWORD2024",
        ):
            with self.subTest(password):
                self.assertIsNotNone(rule.search(f"postgres://app:{password}@db/app"))

    def test_no_file_of_this_repository_raises_an_alert(self) -> None:
        # The CI runs the guard on its own pull requests. Split a test text that looks like a credential.
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        for path in ROOT.rglob("*"):
            name = path.relative_to(ROOT)
            if path.is_file() and not {".git", "__pycache__"} & set(name.parts):
                for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").split("\n"), 1):
                    alerts = [rule for rule, pattern in git_diff.CREDENTIAL_RULES if pattern.search(line)]
                    self.assertEqual(alerts, [], f"{name}:{number}")

    def test_words_that_only_start_like_a_key_are_not_keys(self) -> None:
        rules = dict(_load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py").CREDENTIAL_RULES)
        # scikit-learn writes the first one into every notebook that shows a model.
        self.assertIsNone(rules["api-key-sk"].search('<label class="sk-' + 'toggleable__label-arrow">'))
        self.assertIsNone(rules["pypi-token"].search("name: pypi-publish-with-trusted-publishing"))
        # Words of other languages that end in "sk" after a letter with an accent, the last one in the form that macOS writes.
        for text in ("Gda\u0144sk-Wrzeszcz-Grunwaldzka-12", "p\u00e5sk-kampanj-2024-erbjudande", "Gdan\u0301sk-Wrzeszcz-Grunwaldzka-12"):
            with self.subTest(text):
                self.assertIsNone(rules["api-key-sk"].search(text))
        for key in ("abcdefgH1" * 4, "FbtulAwq_bAKMnPNNRhUlg", "proj-" + "abcd" * 6, "ant-api03-" + "abcd" * 6, "live-" + "abcd" * 6):
            with self.subTest(key):
                self.assertIsNotNone(rules["api-key-sk"].search(f"sk-{key}"))
        self.assertIsNotNone(rules["pypi-token"].search("pypi-" + "AgEIcHlwaS5vcmc" + "abCD" * 10))

    def test_templates_of_env_files_are_allowed_by_name(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        for name, sensitive in (
            (".env.example", False), ("web/.env.local.example", False), (".env.production.sample", False), (".env.dist", False),
            (".env", True), (".env.local", True), (".env.production", True), (".env.example.local", True), (".env.examples", True),
        ):
            with self.subTest(name):
                self.assertEqual(git_diff._is_sensitive_or_lockfile(name, ())[1], sensitive)

    def test_a_path_cannot_be_left_out_with_an_exclamation_mark(self) -> None:
        # Git reads it as a file with this name, so the guard would scan nothing and stay green.
        for value in ("!fixtures", "src\n!src/fixtures/**"):
            with self.subTest(value):
                proc, out = self.run_action(
                    AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_DIFF_PATHS=value, AO_COMMENT_ON_PR="false",
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("diff-paths names the paths to scan and cannot leave one out with '!'", proc.stdout + proc.stderr)

    def test_a_workspace_that_git_does_not_trust_gives_the_reason(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        empty = self.root / "empty.gitconfig"
        empty.write_text("", encoding="utf-8")
        env = {
            "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1", "GIT_CONFIG_GLOBAL": str(empty), "GIT_CONFIG_SYSTEM": str(empty),
        }
        with mock.patch.dict(os.environ, env):
            with self.assertRaisesRegex(ValueError, "another user owns it.*safe.directory"):
                git_diff.collect_git_diff(self.repo, base_ref="main")

    def test_a_missing_git_and_a_missing_base_give_the_reason(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        with self.assertRaisesRegex(ValueError, "Name a branch as origin/main.*fetch-depth: 0"):
            git_diff.collect_git_diff(self.repo, base_ref="release")
        with mock.patch.dict(os.environ, {"PATH": str(self.root)}):
            with self.assertRaisesRegex(ValueError, "Git was not found on the runner"):
                git_diff.collect_git_diff(self.repo, base_ref="main")

    def test_a_checkout_of_the_base_branch_is_refused(self) -> None:
        # pull_request_target checks out the default branch, so nothing of the pull request is in the workspace.
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request_target", "GITHUB_SHA": base}):
            with self.assertRaisesRegex(ValueError, "pull_request_target.*use the pull_request event"):
                git_diff.collect_git_diff(self.repo, base_ref="main")
            self._git("checkout", "-b", "feat/of-a-fork")
            (self.repo / "src" / "billing.py").write_text("PRICE = 21\n", encoding="utf-8")
            self._git("commit", "-am", "the commit of the pull request")
            self.assertEqual(git_diff.collect_git_diff(self.repo, base_ref="main").changed_files, 1)
            # A pull request from the default branch into a release branch has the same commit as its head.
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
            event = self.root / "event.json"
            event.write_text(json.dumps({"pull_request": {"head": {"sha": head}}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"GITHUB_SHA": head, "GITHUB_EVENT_PATH": str(event)}):
                self.assertEqual(git_diff.collect_git_diff(self.repo, base_ref="main").changed_files, 1)

    def test_a_long_line_of_database_addresses_is_scanned_quickly(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        rule = dict(git_diff.CREDENTIAL_RULES)["db-uri-password"]
        self.assertTrue(rule.search(f"postgres://app:{'x' * 1500}@db/app"))
        started = time.monotonic()
        self.assertIsNone(rule.search("redis://a:" * 20_000))
        self.assertLess(time.monotonic() - started, 8)

    def test_a_long_line_with_many_dots_or_hyphens_is_redacted_quickly(self) -> None:
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        for unit in ("-1.5c.3", "a-", "secret."):  # as in the path of an icon, a class name and a minified script
            with self.subTest(unit):
                line = unit * (20_000 // len(unit))
                started = time.monotonic()
                self.assertEqual(git_diff.redact_secrets(line, ()), line)
                self.assertLess(time.monotonic() - started, 4)
        for text, kept in (
            ("MY_APP.client-secret = hunter2hunter2", "MY_APP.client-secret = [REDACTED]"),
            ("secret.token.password: 'hunter2hunter2'", "secret.token.password: '[REDACTED]'"),
            ("x.auth-key=hunter2hunter2 y", "x.auth-key=[REDACTED] y"),
        ):
            with self.subTest(text):
                self.assertEqual(git_diff.redact_secrets(text, ()), kept)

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

    def test_a_binary_file_that_only_moves_or_gets_a_new_mode_is_not_source(self) -> None:
        for name in ("manual.pdf", "tool.bin"):
            (self.repo / name).write_bytes(b"\x00\x01" * 800 + name.encode())
        self._git("add", ".")
        self._git("commit", "-m", "two binary files")
        self._git("checkout", "-b", "feat/move")
        (self.repo / "tests").mkdir()
        self._git("mv", "manual.pdf", "tests/manual.pdf")
        self._git("update-index", "--chmod=+x", "tool.bin")
        self._git("commit", "-m", "move one and change the mode of the other")

        proc, out = self.run_action(AO_API_KEY="", AO_DIFF_BASE_REF="main", AO_COMMENT_ON_PR="false")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("test-coverage-touch=SKIP", out["pesco-checks"])
        self.assertEqual((out["binary-files"], out["test-files"]), (out["diff-files"], "0"))

    def test_a_binary_file_replaced_by_a_symbolic_link_keeps_the_added_line(self) -> None:
        (self.repo / "tool").write_bytes(b"\x00\x01" * 800)
        self._git("add", ".")
        self._git("commit", "-m", "a binary file")
        self._git("checkout", "-b", "feat/link")
        target = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"], cwd=self.repo, input=b"src/app.py", capture_output=True, check=True,
        ).stdout.decode().strip()
        self._git("update-index", "--cacheinfo", f"120000,{target},tool")  # works on Windows too
        self._git("commit", "-m", "replace it by a link")
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        bundle = git_diff.collect_git_diff(self.repo, base_ref="main")
        self.assertEqual([(s.path, s.additions, s.deletions) for s in bundle.all_files], [("tool", 1, 0)])

    def test_white_space_or_quotes_around_a_sensitive_name_do_not_hide_it(self) -> None:
        # On Linux a shell script with Windows line ends writes ".env\r".
        git_diff = _load_module("git_diff_under_test", ROOT / "github_action" / "git_diff.py")
        for name in (
            ".env\r", ".env ", " .env", ".env\u00a0", '".env"', "a/ .env", "deploy/id_rsa ", "prod.pem\r", "app/secrets.yml\r",
            "'.env'", 'config/".env"', "config/'.npmrc'",
        ):
            with self.subTest(name):
                self.assertEqual(git_diff._is_sensitive_or_lockfile(name, ()), (True, True, False))
        for name in (".env.example ", 'config/".env.example"', 'docs/"a".md'):
            with self.subTest(name):
                self.assertEqual(git_diff._is_sensitive_or_lockfile(name, ()), (False, False, False))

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
