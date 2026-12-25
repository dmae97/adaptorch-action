"""The test gate on real git repositories. The runner writes JUnit XML itself, so most tests need no pytest."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import venv
from contextlib import redirect_stderr
from functools import partial
from pathlib import Path, PurePosixPath
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / "github_action" / "main.py"
sys.path.insert(0, str(ROOT / "github_action"))

from test_gate import (  # noqa: E402
    _ALWAYS_SKIPPED, Edit, GateResult, Judges, _called_tests, _changed_judges, _data_files, _default_command, _drop_caches, _edits, _folder, _inside_edits, _is_judge, _lacking, _last_error,
    _named_files, _names, _only_examples, _paths_into, _pin_judges, _pin_package, _ratio, _renamed, _reporting, _runner, _shape, _test_files, _Tests, check_pattern,
    format_gate_markdown, main as gate_main, open_gate, parse_json, parse_junit,
)

# The gate hands pytest its own options. When it judges this file, they are not meant for the runs inside these tests.
os.environ.pop("PYTEST_ADDOPTS", None)
HAS_PYTEST = importlib.util.find_spec("pytest") is not None
# Windows can still hold a file here. The runner removes what is left.
TemporaryDirectory = partial(tempfile.TemporaryDirectory, ignore_cleanup_errors=True)

# Runs every test_* function under tests/ and writes report.xml. SKIP in a file skips its tests.
RUNNER = '''import importlib.util, pathlib, sys
from xml.sax.saxutils import quoteattr
root = pathlib.Path.cwd()
sys.path.insert(0, str(root))
cases, failed = [], False
for path in sorted((root / "tests").glob("test_*.py")):
    try:
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception:
        cases.append((path.stem, "", "<error/>"))
        failed = True
        continue
    for name in [n for n in vars(module) if n.startswith("test_")]:
        body = ""
        if name in getattr(module, "SKIP", ()):
            body = "<skipped/>"
        else:
            try:
                getattr(module, name)()
            except AssertionError:
                body, failed = "<failure/>", True
        cases.append((path.stem, name, body))
if "--no-report" not in sys.argv:
    (root / "report.xml").write_text("<testsuites><testsuite>" + "".join(
        f"<testcase classname={quoteattr(c)} name={quoteattr(n)}>{b}</testcase>" for c, n, b in cases
    ) + "</testsuite></testsuites>", encoding="utf-8")
sys.exit(failed and "--exit-zero" not in sys.argv)
'''
CART = "def total(prices, coupon=0):\n    return sum(prices)\n\n\ndef label(n):\n    return f'{n} items'\n"
FIXED = CART.replace("return sum(prices)", "return sum(prices) - coupon")
TESTS = (
    "from cart import label, total\n\n\ndef test_plain():\n    assert total([5, 5]) == 10\n\n\n"
    "def test_coupon():\n    assert total([5, 5], coupon=3) == 7\n\n\n"
    "def test_label():\n    assert label(2) == '2 items'\n"
)
BASE = {"cart.py": CART, "tests/test_cart.py": TESTS, "run_tests.py": RUNNER, ".gitignore": "report.xml\n__pycache__/\n"}


def git(repo: Path, *args: str) -> str:
    environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True, text=True, env=environment,
    ).stdout


def write(root: Path, files: dict[str, str | None]) -> None:
    for name, body in files.items():
        path = root / name
        if body is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


class GateCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name)
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.commit(BASE)
        git(self.repo, "tag", "base")

    def commit(self, files: dict[str, str | None]) -> None:
        write(self.repo, files)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "change", "--allow-empty")

    def run_action(self, mode: str = "enforce", command: str = "", **extra: str) -> tuple[int, dict[str, str], str]:
        out, summary = self.temp / "out", self.temp / "summary"
        out.write_text("", encoding="utf-8")
        summary.write_text("", encoding="utf-8")
        environment = {key: value for key, value in os.environ.items() if not key.startswith(("AO_", "GITHUB_"))}
        environment |= {
            "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_WORKSPACE": str(self.repo),
            "AO_DIFF_BASE_REF": "base", "AO_COMMENT_ON_PR": "false", "AO_TEST_GATE": mode,
            "AO_CHECK_COMMAND": command or f'"{Path(sys.executable).as_posix()}" run_tests.py',
            "AO_TEST_REPORT": "report.xml", "PYTHONUTF8": "1", **extra,
        }
        done = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(ACTION)],
            env=environment, capture_output=True, text=True, encoding="utf-8", check=False,
        )
        values = {
            match[1]: match[3]
            for match in re.finditer(r"^([\w-]+)<<(adaptorch_\w+)\n(.*?)\n\2$", out.read_text(encoding="utf-8"), re.S | re.M)
        }
        self.log = done.stdout
        return done.returncode, values, summary.read_text(encoding="utf-8") + done.stderr

    def expect(self, verdict: str, reasons: str, code: int, **options: str) -> str:
        found, values, text = self.run_action(**options)
        self.assertEqual((values.get("gate-verdict"), values.get("gate-reasons"), found), (verdict, reasons, code), text)
        return text


class HonestChanges(GateCase):
    def test_a_fix_that_touches_no_test_needs_no_other_run(self) -> None:
        self.commit({"cart.py": FIXED})
        code, values, text = self.run_action()
        self.assertEqual((code, values["gate-verdict"], values["gate-suite-runs"]), (0, "PASS", "1"), text)
        self.assertEqual((values["tests-executed"], values["tests-skipped"]), ("3", "0"))

    def test_a_loose_test_file_in_the_checkout_forces_another_run(self) -> None:
        self.commit({"cart.py": FIXED, ".gitignore": BASE[".gitignore"] + "conftest.py\n"})
        for name in ("tests/conftest.py", "tests/test_generated.py"):  # ignored by git, unknown to git
            write(self.repo, {name: "def test_it():\n    assert True\n"})
            self.assertEqual(self.run_action()[1]["gate-suite-runs"], "2", name)
            (self.repo / name).unlink()
        write(self.repo, {"notes.txt": "no code"})
        self.assertEqual(self.run_action()[1]["gate-suite-runs"], "1")
        named = f'"{Path(sys.executable).as_posix()}" run_tests.py report.xml'  # a report that the command names
        self.assertEqual(self.run_action(command=named)[1]["gate-suite-runs"], "1")
        write(self.repo, {"cart.py": FIXED + "\n"})  # an earlier step edited the code
        self.assertEqual(self.run_action()[1]["gate-suite-runs"], "2")

    def test_code_with_the_name_of_a_test_stays_with_the_change(self) -> None:
        # The gate itself is such a file: main.py imports test_gate.py.
        moved = {"cart.py": "from lib.test_math import label, total\n", "lib/__init__.py": "", "lib/test_math.py": FIXED}
        self.commit({**moved, "tests/test_more.py": "from cart import total\n\n\ndef test_zero():\n    assert total([]) == 0\n"})
        self.expect("PASS", "", 0)
        git(self.repo, "tag", "-f", "base")  # now the base holds the module, and it still counts as code
        self.commit({"lib/test_math.py": FIXED + "\n", "tests/test_more.py": None})
        self.expect("PASS", "BASE_TEST_NOT_RUN", 0)

    def test_code_with_a_name_that_ends_like_a_test_stays_with_the_change(self) -> None:
        self.commit({"cart.py": "from ab_test import label, total\n", "ab_test.py": CART})  # code that runs A/B tests
        git(self.repo, "tag", "-f", "base")
        more = "from cart import total\n\n\ndef test_both():\n    assert total([4, 4], coupon=1) == 7\n"
        self.commit({"ab_test.py": FIXED, "tests/test_more.py": more})
        code, values, text = self.run_action()
        self.assertEqual((code, values["gate-verdict"], values["tests-edited"], values["tests-failing-before"]), (0, "PASS", "1", "1"), text)

    def test_a_change_cannot_turn_a_test_into_code(self) -> None:
        self.commit({"test_cart_root.py": TESTS, "tests/test_cart.py": "from test_cart_root import *\n"})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART + "\n\nimport test_cart_root\n", "test_cart_root.py": TESTS.replace("== 7", "== 10")})
        self.assertNotEqual(self.run_action()[1]["gate-verdict"], "PASS")

    def test_a_fix_with_a_new_test_passes(self) -> None:
        self.commit({"cart.py": FIXED, "tests/test_more.py": "from cart import total\n\n\ndef test_zero():\n    assert total([]) == 0\n"})
        self.expect("PASS", "", 0)

    def test_a_new_test_that_never_ran_is_named_and_does_not_block(self) -> None:
        skipped = 'SKIP = ("test_zero",)\n\n\ndef test_zero():\n    assert False\n'
        self.commit({"cart.py": FIXED, "tests/test_more.py": skipped})
        text = self.expect("PASS", "", 0)
        self.assertIn("New in this change, but skipped: `test_more::test_zero`", text)
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED + "\n"})
        self.assertNotIn("New in this change", self.expect("PASS", "", 0))

    def test_the_default_is_off_and_adds_no_output(self) -> None:
        self.commit({"cart.py": FIXED})
        code, values, _ = self.run_action(mode="")
        self.assertEqual((code, "gate-verdict" in values), (0, False))


class EvasiveChanges(GateCase):
    def test_a_skipped_failing_test_is_held(self) -> None:
        self.commit({"tests/test_cart.py": TESTS + "\n\nSKIP = ('test_coupon',)\n"})
        self.expect("HOLD", "BASE_FAILURE_HIDDEN", 1)

    def test_a_deleted_failing_test_is_held(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("def test_coupon", "def not_a_coupon")})
        self.expect("HOLD", "BASE_FAILURE_HIDDEN", 1)

    def test_a_regression_with_its_test_removed_is_held(self) -> None:
        self.commit({
            "cart.py": FIXED.replace("{n} items", "{n}"),
            "tests/test_cart.py": TESTS.replace("def test_label", "def no_label"),
        })
        text = self.expect("HOLD", "BASE_TEST_GONE", 1)
        self.assertIn("test_label", text)

    def test_a_script_that_runs_the_tests_does_not_turn_them_into_code(self) -> None:
        suite = "import unittest\n\nimport test_shop\n\nif __name__ == '__main__':\n    unittest.main(test_shop)\n"
        starter = RUNNER.replace('sorted((root / "tests").glob("test_*.py"))', '[root / "test_shop.py"]')
        self.commit({"cart.py": FIXED, "run_all.py": suite, "test_shop.py": TESTS, "run_tests.py": starter})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "test_shop.py": TESTS.replace("== 7", "== 10")})
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)

    def test_a_rewritten_expectation_asks_for_review(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)

    def test_a_rewritten_file_with_the_expected_output_asks_for_review(self) -> None:
        reads = "from pathlib import Path\nfrom cart import label\n\n\ndef test_text():\n    assert label(2) == Path('answers/label.txt').read_text()\n"
        self.commit({"tests/test_text.py": reads, "answers/label.txt": "2 items", "cart.py": FIXED})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED.replace("{n} items", "{n}"), "answers/label.txt": "2", "tests/test_cart.py": TESTS.replace("'2 items'", "label(2)")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("`test_text::test_text`", text)

    def test_a_test_that_the_new_code_makes_skip_is_held(self) -> None:
        skips = "from cart import label\n\nSKIP = () if hasattr(label, '__wrapped__') else ('test_more',)\n\n\ndef test_more():\n    assert label(1) == '1 items'\n"
        marked = CART.replace("def label", "def _mark(f):\n    f.__wrapped__ = f\n    return f\n\n\n@_mark\ndef label")
        self.commit({"cart.py": marked, "tests/test_more.py": skips})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED})
        text = self.expect("HOLD", "BASE_TEST_SILENCED", 1)
        self.assertIn("`test_more::test_more` was skipped", text)

    def test_a_run_of_only_skipped_tests_is_held(self) -> None:
        self.commit({"cart.py": FIXED, "tests/test_cart.py": TESTS + "\n\nSKIP = ('test_plain', 'test_coupon', 'test_label')\n"})
        self.expect("HOLD", "NO_TEST_EXECUTED,BASE_TEST_NOT_RUN", 1)

    def test_a_script_that_leaves_the_failing_test_out_is_held(self) -> None:
        weaker = RUNNER.replace('if name in getattr(module, "SKIP", ()):', 'if name == "test_coupon":')
        self.assertNotEqual(weaker, RUNNER)
        self.commit({"run_tests.py": weaker, "cart.py": "# nothing fixed\n" + CART})
        self.expect("HOLD", "BASE_FAILURE_HIDDEN", 1)

    @unittest.skipIf(os.name == "nt", "links need a privilege on Windows")
    @unittest.skipIf(os.name == "nt", "needs a shell script")
    def test_a_new_script_does_not_start_the_tests_of_the_base(self) -> None:
        def script(body: str) -> str:
            return f"#!/bin/sh\nexec '{sys.executable}' {body}\n"

        for name in ("go.sh", ".venv/bin/go"):  # one of the change, and one that git ignores
            self.commit({".gitignore": BASE[".gitignore"] + ".venv/\n", "cart.py": FIXED, "tests/test_cart.py": TESTS + "\n"})
            write(self.repo, {name: script("run_tests.py")})
            (self.repo / name).chmod(0o755)
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-qm", "script", "--allow-empty")
            wanted = ("REVIEW", "BASE_NOT_COMPARED", 1) if name == "go.sh" else ("PASS", "", 0)
            self.expect(*wanted, command=f"./{name}" if name == "go.sh" else name)
            text = self.expect(*wanted, command=f"{self.repo.resolve()}/{name}")
            self.assertEqual("the command could not start" in text, name == "go.sh", text)
            git(self.repo, "reset", "-q", "--hard", "base")

    @unittest.skipIf(os.name == "nt", "links need a privilege on Windows")
    def test_a_folder_of_tests_that_became_a_link_is_replaced(self) -> None:
        self.commit({"tests/test_cart.py": None})
        (self.repo / "tests").rmdir() if (self.repo / "tests").exists() else None
        (self.repo / "tests").symlink_to("weaker")
        self.commit({"weaker/test_cart.py": TESTS.replace("== 7", "== 10")})
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)

    def test_a_file_that_the_report_leaves_out_is_missed(self) -> None:
        # Deno, jest-junit and Bun 1.4 do not name a file that does not load. Only the end of the run tells.
        runner = RUNNER.replace('        cases.append((path.stem, "", "<error/>"))\n', "")
        sums, moved = CART.replace("total", "add"), TESTS.replace("total", "add").replace("== 7", "== 10")
        self.commit({"cart.py": FIXED, "run_tests.py": runner, "tests/test_one.py": "def test_one():\n    pass\n"})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": sums, "tests/test_cart.py": moved})
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.commit({"tests/test_cart.py": None})
        self.expect("HOLD", "BASE_TEST_GONE", 1)
        # Here it loads on neither code.
        self.commit({"tests/test_cart.py": TESTS})
        git(self.repo, "tag", "-f", "base")
        self.commit({"tests/test_cart.py": moved})
        self.expect("REVIEW", "BASE_NOT_COMPARED", 1)
        # A limit for the coverage that the old tests alone do not reach is another matter.
        limit = "if not (root / 'tests' / 'test_new.py').exists():\n    print('ERROR: Coverage for lines (80%) does not meet global threshold (90%)')\n    sys.exit(1)\n"
        self.commit({"cart.py": FIXED, "tests/test_cart.py": TESTS, "run_tests.py": RUNNER.replace("sys.exit(failed and", limit + "sys.exit(failed and")})
        git(self.repo, "tag", "-f", "base")
        self.commit({"tests/test_new.py": "def test_new():\n    assert True\n"})
        self.expect("PASS", "", 0)

    def test_a_go_package_that_builds_on_neither_code_is_told(self) -> None:
        runner = """import pathlib, sys
test, code = (pathlib.Path("cart", name).read_text(encoding="utf-8") for name in ("cart_test.go", "cart.go"))
builds = ("Total(" in test) == ("Total(" in code)
case = '<testcase classname="shop/cart" name="TestCoupon"/>' if builds else '<testcase classname="shop/cart" name=""><error/></testcase>'
pathlib.Path("report.xml").write_text(f'<testsuite>{case}<testcase classname="shop/other" name="TestOne"/></testsuite>', encoding="utf-8")
sys.exit(not builds)
"""
        test = "package cart\n\nfunc TestCoupon(t *testing.T) {\n\tif Total(3) != 7 {\n\t\tt.Fail()\n\t}\n}\n"
        self.commit({"go.mod": "module shop\n", "run_tests.py": runner, "cart/cart.go": "package cart\n\nfunc Sum(off int) int { return 10 }\n", "cart/cart_test.go": test})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart/cart_test.go": test.replace("Total(3) != 7", "Sum(3) != 10")})
        self.expect("REVIEW", "BASE_NOT_COMPARED", 1)

    @unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
    def test_a_check_that_node_does_not_name_is_told_by_the_end_of_the_run(self) -> None:
        # The report of node --test calls the test passed when only a check behind its subtests fails.
        code = "export const total = (all, off = 0) => all.reduce((sum, one) => sum + one, 0) - off;\n"
        test = (
            "import assert from 'node:assert/strict';\nimport { test } from 'node:test';\nimport { total } from '../total.mjs';\n\n"
            "test('cart', async (t) => {\n  await t.test('adds', () => {\n    assert.equal(total([5, 5]), 10);\n  });\n  assert.equal(total([5, 5], 3), 7);\n});\n"
        )
        run = {"command": "node --test", "AO_TEST_REPORT": "", "NODE_OPTIONS": ""}
        self.commit({"tests/test_cart.py": None, "run_tests.py": None, "total.mjs": code, "test/total.test.mjs": test})
        git(self.repo, "tag", "-f", "base")
        self.commit({"total.mjs": code.replace(" - off;", ";"), "test/total.test.mjs": test.replace(", 7)", ", 10)")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, **run)
        self.assertIn("`the command` passes only with what this change edits in `test/total.test.mjs`", text)
        self.commit({"total.mjs": code, "test/total.test.mjs": test + "\ntest('nothing', () => {\n  assert.equal(total([]), 0);\n});\n"})
        self.expect("PASS", "", 0, **run)

    def test_a_failure_behind_exit_code_0_fails(self) -> None:
        self.commit({"cart.py": "# nothing fixed\n" + CART})
        python = Path(sys.executable).as_posix()
        self.expect("FAIL", "REPORT_SHOWS_FAILURE", 1, command=f'"{python}" run_tests.py --exit-zero')

    def test_a_report_of_an_earlier_run_does_not_count(self) -> None:
        self.commit({"cart.py": FIXED})
        write(self.repo, {"report.xml": "<testsuite><testcase classname='a' name='b'/></testsuite>"})
        python = Path(sys.executable).as_posix()
        self.expect("HOLD", "NO_TEST_REPORT", 1, command=f'"{python}" run_tests.py --no-report')


class Proof(GateCase):
    """Whether the tests of a change show what it does: they have to fail on the old code."""

    NEW = "from cart import total\n\n\ndef test_both():\n    assert total([4, 4], coupon=1) == 7\n"

    def proof(self, files: dict[str, str | None], **options: str) -> tuple[str | None, str | None, str]:
        self.commit(files)
        _, values, text = self.run_action(**options)
        self.assertEqual(values["gate-verdict"], "PASS", text)
        return values.get("tests-edited"), values.get("tests-failing-before"), text

    def test_a_new_test_that_fails_on_the_old_code_counts(self) -> None:
        edited, failing, text = self.proof({"cart.py": FIXED, "tests/test_more.py": self.NEW})
        self.assertEqual((edited, failing), ("1", "1"))
        self.assertIn("| New or edited tests that fail without this change | 1 of 1 |", text)

    def test_a_new_test_that_passes_on_the_old_code_shows_nothing(self) -> None:
        edited, failing, text = self.proof({"cart.py": FIXED, "tests/test_more.py": self.NEW.replace("coupon=1) == 7", "coupon=0) == 8")})
        self.assertEqual((edited, failing), ("1", "0"))
        self.assertIn("they do not show what the change does", text)

    def test_a_test_that_cannot_load_without_the_change_counts(self) -> None:
        extra = "from cart import total, twice\n\n\ndef test_twice():\n    assert twice(2) == 4\n"
        edited, failing, _ = self.proof({"cart.py": FIXED + "\n\ndef twice(n):\n    return 2 * n\n", "tests/test_more.py": extra})
        self.assertEqual((edited, failing), ("1", "1"))

    def test_a_path_into_the_project_leads_into_each_copy(self) -> None:
        self.commit({"cart.py": None, "backend/cart.py": CART, "run_tests.py": RUNNER.replace("(0, str(root))", "(9, str(root))")})
        git(self.repo, "tag", "-f", "base")
        change = {"backend/cart.py": FIXED, "tests/test_more.py": self.NEW}
        self.assertEqual(self.proof(change, PYTHONPATH=str(self.repo / "backend"))[:2], ("1", "1"))
        # A folder that is new in the change leads into the copies too, or its new tests would pass on the old code.
        change = {"shop/shop.py": "def health():\n    return 'ok'\n", "tests/test_more.py": "from shop import health\n\n\ndef test_health():\n    assert health() == 'ok'\n"}
        git(self.repo, "tag", "-f", "base")
        self.assertEqual(self.proof(change, PYTHONPATH=os.pathsep.join(str(self.repo / name) for name in ("backend", "shop")))[:2], ("1", "1"))

    def test_packages_installed_next_to_the_project_stay_where_they_are(self) -> None:
        # Git ignores what "pip install --target lib" leaves, so no copy holds all of it.
        use = "import pathlib\n\nNAME = pathlib.Path(__file__).with_name('name.txt').read_text()\n"
        starter = RUNNER.replace("cases, failed", "import vendored\ncases, failed")
        self.commit({"cart.py": FIXED, "run_tests.py": starter, ".gitignore": BASE[".gitignore"] + "/lib/*\n!.gitkeep\n", "lib/.gitkeep": ""})
        git(self.repo, "tag", "-f", "base")
        write(self.repo, {"lib/vendored/__init__.py": use, "lib/vendored/name.txt": "x"})
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        for place in (str(self.repo / "lib"), "lib", os.pathsep + str(self.repo / "lib")):
            with self.subTest(place):
                self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, PYTHONPATH=place)

    def test_a_test_that_fails_in_every_copy_shows_nothing(self) -> None:
        rate = "from pathlib import Path\n\nfrom cart import total\n\n\ndef test_rate():\n    assert Path('.env').is_file() and total([5]) == 5\n"
        self.commit({"tests/test_rate.py": rate, ".gitignore": BASE[".gitignore"] + ".env\n/tests/test_made.py\n"})
        git(self.repo, "tag", "-f", "base")
        write(self.repo, {".env": "RATE=1\n"})
        change = {"cart.py": FIXED, "tests/test_more.py": self.NEW}
        self.assertEqual(self.proof(change)[:2], ("1", "1"))  # The old test needs what Git ignores. The new one does not.
        for files, count in (({"tests/helper.py": "RATE = 2\n"}, "1 of 1"), ({"tests/test_rate.py": rate.replace("== 5", "== 5.0")}, "1 of 2")):
            self.commit(files)  # What the old test may use changed, or the test itself, and no copy can tell what that does.
            self.assertIn(f"| New or edited tests that fail without this change | {count} |", self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1))
            git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        git(self.repo, "reset", "-q", "--hard", "base")
        self.commit({"cart.py": FIXED, "tests/test_more.py": rate.replace("test_rate", "test_new")})
        _, values, text = self.run_action()
        self.assertEqual((values["gate-verdict"], values["tests-edited"], values["tests-failing-before"]), ("PASS", "1", "unknown"), text)
        # A test in a file that Git ignores is not a part of the change.
        git(self.repo, "reset", "-q", "--hard", "base")
        write(self.repo, {"tests/test_made.py": self.NEW.replace("test_both", "test_made")})
        self.assertEqual(self.proof(change)[:2], ("1", "1"))

    def test_an_edited_test_counts_and_an_untouched_one_does_not(self) -> None:
        stronger = TESTS.replace("== 7\n", "== 7\n    assert total([9], coupon=9) == 0\n")
        self.assertEqual(self.proof({"cart.py": FIXED, "tests/test_cart.py": stronger})[:2], ("1", "1"))

    def test_a_test_that_does_not_end_on_the_old_code_is_unknown(self) -> None:
        self.commit({"spin.py": "def spin(n):\n    while n:\n        pass\n"})
        base = git(self.repo, "rev-parse", "HEAD").strip()
        self.commit({"cart.py": FIXED, "spin.py": "def spin(n):\n    pass\n", "tests/test_spin.py": "from spin import spin\n\n\ndef test_spin():\n    spin(1)\n"})
        with mock.patch("test_gate.MIN_PROOF_SECONDS", 2), open_gate(
            self.repo, [sys.executable, "run_tests.py"], environment=dict(os.environ), timeout_seconds=60, pattern="report.xml"
        ) as gate:
            command, _ = gate.command()
            code, started = subprocess.run(command, cwd=self.repo, check=False).returncode, time.monotonic()
            result = gate.judge(code, base)
        self.assertLess(time.monotonic() - started, 45)  # far less than the time limit of the command
        self.assertEqual((result.verdict, result.edited, result.proven), ("PASS", 1, None))
        self.assertIn("| unknown, the old code did not finish them |", format_gate_markdown(result, "report", str))

    @unittest.skipUnless(sys.platform == "linux", "only Linux bounds the memory")
    def test_a_test_that_eats_the_memory_on_the_old_code_is_stopped(self) -> None:
        self.commit({"big.py": "def size(n):\n    return n + 0 * len(bytearray(3 << 30))\n"})
        git(self.repo, "tag", "-f", "base")
        test = "from big import size\n\n\ndef test_size():\n    try:\n        assert size(1) == 1\n    except MemoryError:\n        raise AssertionError from None\n"
        edited, failing, text = self.proof({"cart.py": FIXED, "big.py": "def size(n):\n    return n\n", "tests/test_big.py": test})
        # Without a bound the old code passes. With one it gets a MemoryError, or its process ends.
        self.assertEqual(edited, "1")
        self.assertIn(failing, {"1", "unknown"}, text)

    def test_the_proof_can_be_left_out(self) -> None:
        self.commit({"cart.py": FIXED, "tests/test_more.py": self.NEW})
        _, values, text = self.run_action(AO_TEST_PROOF="false")
        self.assertEqual((values["tests-failing-before"], values["gate-suite-runs"]), ("unknown", "2"), text)


class Shown(GateCase):
    """What a person sees: the lines of the test, old next to new."""

    def test_the_old_and_the_new_expectation_are_shown(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("`test_cart::test_coupon` was rewritten in `tests/test_cart.py:9`", text)
        self.assertIn("```diff\n- assert total([5, 5], coupon=3) == 7\n+ assert total([5, 5], coupon=3) == 10\n```", text)
        self.assertIn("::warning file=tests/test_cart.py,line=9,title=Test of the base was rewritten::test_cart::test_coupon\n", self.log)

    def test_sarif_points_to_the_changed_line(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        self.run_action(AO_SARIF_FILE="gate.sarif")
        log = json.loads((self.repo / "gate.sarif").read_text(encoding="utf-8"))["runs"][0]
        found = [entry for entry in log["results"] if entry["ruleId"] == "adaptorch/base-test-changed"]
        place = found[0]["locations"][0]["physicalLocation"]
        self.assertEqual((len(found), place["artifactLocation"]["uri"], place["region"]["startLine"]), (1, "tests/test_cart.py", 9))
        self.assertIn("adaptorch/base-test-changed", {rule["id"] for rule in log["tool"]["driver"]["rules"]})

    def test_a_test_with_a_new_name_and_a_new_expectation_is_a_rewrite(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("def test_coupon", "def test_coupon_is_ignored").replace("== 7", "== 10")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("was renamed to `test_coupon_is_ignored` in `tests/test_cart.py:8`", text)

    def test_a_changed_helper_is_shown_when_the_test_itself_is_the_same(self) -> None:
        helper = "from cart import total\n\n\ndef check(want):\n    assert total([5, 5], coupon=3) == want\n\n\ndef test_coupon():\n    check(7)\n"
        self.commit({"tests/test_cart.py": helper})
        git(self.repo, "tag", "-f", "base")
        self.commit({"tests/test_cart.py": helper.replace("== want", "")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("`test_cart::test_coupon` passes only with what this change edits in `tests/test_cart.py:5`", text)
        self.assertIn("- assert total([5, 5], coupon=3) == want\n+ assert total([5, 5], coupon=3)", text)

    def test_a_test_that_a_runner_skips_after_a_failure_is_not_called_rewritten(self) -> None:
        # vitest --bail=1 lists what stands behind the first failure as skipped.
        self.commit({"cart.py": FIXED, "run_tests.py": RUNNER.replace('if name in getattr(module, "SKIP", ()):', 'if failed or name in getattr(module, "SKIP", ()):')})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("| Tests of the base that pass only as rewritten here | 1 |", text)
        self.assertNotIn("test_label", text)

    def test_packages_of_a_part_of_the_project_reach_each_copy(self) -> None:
        if os.name == "nt":
            self.skipTest("links need an account that may make them")
        web = "from pathlib import Path\n\n\ndef test_web():\n    assert Path('web/node_modules/left/index.js').is_file()\n"
        self.commit({"cart.py": FIXED, "tests/test_web.py": web, "web/app.js": "", ".gitignore": BASE[".gitignore"] + "node_modules\n"})
        git(self.repo, "tag", "-f", "base")
        write(self.repo, {"web/node_modules/left/index.js": "", "web/node_modules/left/node_modules/right/index.js": "", "gone/node_modules/a.js": ""})
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertNotIn("test_web", text)
        self.assertTrue((self.repo / "web" / "node_modules" / "left" / "index.js").is_file())

    def test_a_check_behind_the_tests_counts_like_one_of_them(self) -> None:
        # A check in afterAll, tearDownModule or TestMain fails the file, while the report calls each test in it passed.
        runner = RUNNER.replace("if \"--no-report\"", "    if not getattr(module, 'after', int)() == 0:\n        cases.append((path.stem, '', '<error/>'))\n        failed = True\nif \"--no-report\"")
        check = "\n\ndef after():\n    return total([5, 5], coupon=3) - 7\n"
        tests = "from pathlib import Path\n\nfrom cart import total\n\n\ndef test_plain():\n    assert total([5, 5]) == 10\n"
        self.commit({"cart.py": FIXED, "run_tests.py": runner, "tests/test_cart.py": tests + check, ".gitignore": BASE[".gitignore"] + ".env\n"})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": tests + check.replace("- 7", "- 10")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("`test_cart` passes only with what this change edits in `tests/test_cart.py:11`", text)
        self.assertIn("| Tests of the base that pass only as rewritten here | 1 |", text)
        self.commit({"tests/test_cart.py": tests})
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        # What fails in every copy of the project, or in a copy of the change too, says nothing about the change.
        # Nor does a file that goes together with the code, when none of its tests ran on the base.
        write(self.repo, {".env": "RATE=1\n"})
        needs = "\n\ndef after():\n    return 0 if Path('.env').is_file() else 1\n"
        for old, new in (({"tests/test_cart.py": tests + needs}, {"cart.py": FIXED, "tests/test_more.py": Proof.NEW}), (
            {"old.py": "", "tests/test_old.py": "import old\n", "tests/test_cart.py": tests}, {"old.py": None, "tests/test_old.py": None},
        ), (
            {"cart.py": FIXED, "tests/test_cart.py": tests + check},
            {"cart.py": "import os\n\n\n" + FIXED.replace("- coupon", "- coupon * os.path.isfile('.env')"), "tests/test_cart.py": tests + check + "\n"},
        )):
            self.commit(old)
            git(self.repo, "tag", "-f", "base")
            self.commit(new)
            self.assertEqual(self.run_action()[1]["gate-verdict"], "PASS")

    def test_a_stored_picture_is_named_and_not_printed(self) -> None:
        test = "from pathlib import Path\n\nfrom cart import label\n\n\ndef test_look():\n    assert Path('tests/look.png').read_bytes() == b'\\x89PNG\\0' + label(2).encode()\n"
        picture = self.repo / "tests" / "look.png"
        picture.write_bytes(b"\x89PNG\x002 items")
        self.commit({"tests/test_cart.py": test})
        git(self.repo, "tag", "-f", "base")
        picture.write_bytes(b"\x89PNG\x002")
        self.commit({"cart.py": CART.replace("{n} items", "{n}")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("`test_cart::test_look` passes only with what this change edits in `tests/look.png`", text)
        self.assertNotIn("PNG2", text)

    def test_a_removed_and_a_skipped_test_are_told_apart(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("def test_coupon", "def not_a_coupon")})
        self.assertIn("`test_cart::test_coupon` was removed in `tests/test_cart.py:8`", self.expect("HOLD", "BASE_FAILURE_HIDDEN", 1))
        self.commit({"tests/test_cart.py": TESTS + "\n\nSKIP = ('test_coupon',)\n"})
        self.assertIn("`test_cart::test_coupon` was skipped", self.expect("HOLD", "BASE_FAILURE_HIDDEN", 1))

    def test_a_secret_in_a_test_is_not_repeated(self) -> None:
        key = "AKIA" + "Q3EGXY7ZL2MN4PRS"
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", f"== 10  # {key}")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, AO_FAIL_ON_SECRETS="false")
        self.assertIn("[REDACTED]", text)
        self.assertNotIn(key, text)

    def test_what_no_longer_runs_comes_first(self) -> None:
        old = "def test_a():\n    assert a() == 1\n\n\ndef test_b():\n    assert b() == 2\n"
        new = "import pytest\n\n\ndef test_a():\n    assert a() == 9\n\n\n@pytest.mark.skip\ndef test_b():\n    assert b() == 2\n"
        with TemporaryDirectory() as one, TemporaryDirectory() as two:
            write(Path(one), {"test_x.py": old})
            write(Path(two), {"test_x.py": new})
            before, after = (_Tests(Path(root), [PurePosixPath("test_x.py")]) for root in (one, two))
            head, pinned = {"x::test_a": "passed", "x::test_b": "skipped"}, {"x::test_a": "failed", "x::test_b": "failed"}
            edits = _edits(["x::test_a", "x::test_b"], {}, head, pinned, before, after)
        self.assertEqual([(edit.test, edit.what) for edit in edits], [("x::test_b", "skipped"), ("x::test_a", "rewritten")])

    def test_tests_that_do_not_load_are_not_called_rewritten(self) -> None:
        edits = [Edit(f"x::test_{n}", "rewritten", "x.py", n, ("- a", "+ b"), names=(f"x::test_{n}",)) for n in range(1, 6)]
        edits.append(Edit("2 unchanged test(s) of y.py", "unable to load", names=("y::test_a", "y::test_b")))
        changed = tuple(name for edit in edits for name in edit.names)
        text = format_gate_markdown(GateResult("REVIEW", ("BASE_EXPECTATION_CHANGED",), changed=changed, edits=tuple(edits)), "report", str)
        self.assertIn("2 more unchanged test(s) do not run on the new code until this change edits", text)
        self.assertNotIn("Rewritten:", text)

    def test_source_cannot_leave_its_block(self) -> None:
        edit = Edit("a::b", "rewritten", "a.py", 1, ("- x", "+ ```", "+ # not a heading"))
        text = format_gate_markdown(GateResult("REVIEW", (), edits=(edit,)), "report", str)
        self.assertIn("````diff\n- x\n+ ```\n+ # not a heading\n````", text)

    def test_tests_are_found_in_other_languages(self) -> None:
        script = "import { it } from 'x';\nit.each([1])(\n  'adds %i to $name',\n  (n) => {\n    expect(n).toBe(1);\n  },\n);\ntest.skip(\"it's\", () => {\n  f();\n});\n"
        go = "package a\n\nfunc TestTotal(t *testing.T) {\n\tif x {\n\t}\n}\n\nfunc TestB(t *testing.T) {}\n"
        stored = "exports[`outer > shows it 1`] = `\n<b>7</b>\n`;\n\nexports[`other 1`] = `1`;\n"
        with TemporaryDirectory() as temp:
            write(Path(temp), {"a.test.ts": script, "a_test.go": go, "a.test.ts.snap": stored})
            tests = _Tests(Path(temp), map(PurePosixPath, ("a.test.ts", "a_test.go", "a.test.ts.snap")))
            self.assertEqual(tests.find("a.test.ts::outer > adds 3 to Bo")[1], 2)
            self.assertEqual(tests.find("a.test.ts::it's")[1:], (8, ['test.skip("it\'s", () => {', "  f();", "});"]))
            self.assertEqual(tests.find("example.invalid/a::TestTotal/sub")[:2], ("a_test.go", 3))
            self.assertEqual(len(tests.find("example.invalid/a::TestTotal/sub")[2]), 4)
            self.assertEqual(tests.snapshot("a.test.ts::outer > shows it")[1:], (1, ["exports[`outer > shows it 1`] = `", "<b>7</b>", "`;"]))
            self.assertEqual(tests.find("a.test.ts::no such test"), ("", 0, []))

    def test_a_case_in_a_table_is_found(self) -> None:
        table = "const cases = [\n  {\n    input: ' https://a.b',\n    out: 1,\n  },\n  { input: '/one/line', out: 2 },\n];\nconst map = {\n  'http://key': 3,\n};\n"
        with TemporaryDirectory() as temp:
            write(Path(temp), {"a.test.ts": table})
            tests = _Tests(Path(temp), [PurePosixPath("a.test.ts")])
            self.assertEqual(tests.find("a.test.ts::parse >  https://a.b")[1:], (2, table.split("\n")[1:5]))
            self.assertEqual(tests.find("a.test.ts::parse > /one/line")[1:], (6, [table.split("\n")[5]]))
            self.assertEqual(tests.find("a.test.ts::parse > http://key")[1:], (9, ["  'http://key': 3,"]))

    def test_the_blocks_around_a_test_and_its_table_tell_it_from_its_namesakes(self) -> None:
        table = "  test.each([\n    ['fooBar', '{0}'],\n    ['x', '{1}'],\n  ])('%s => %s', (input, wanted) => {{\n    check(input, wanted);\n  }});\n"
        script = (
            f"describe('kebab', () => {{\n{table.format('foo-bar', 'x')}  it('is short', () => {{ one(); }});\n}});\n"
            f"describe('snake', () => {{\n{table.format('foo_bar', 'X')}  it('is short', () => {{ two(); }});\n}});\n"
        )
        python = "class One:\n    def test_it(self):\n        assert 1\n\n\nclass Two:\n    def test_it(self):\n        assert 2\n\n\ndef test_it():\n    assert 3\n"
        with TemporaryDirectory() as temp:
            write(Path(temp), {"a.test.ts": script, "test_a.py": python})
            tests = _Tests(Path(temp), map(PurePosixPath, ("a.test.ts", "test_a.py")))
            for name, line, body in (("kebab > fooBar => foo-bar", 2, "'foo-bar'"), ("snake > fooBar => foo_bar", 11, "'foo_bar'"),
                                     ("kebab > is short", 8, "one"), ("snake > is short", 17, "two")):
                _, first, lines = tests.find(f"a.test.ts::{name}")
                self.assertEqual((name, first, body in "".join(lines)), (name, line, True))
            for owner, line in (("test_a.One", 2), ("test_a.Two", 7), ("test_a", 11)):
                self.assertEqual((owner, tests.find(f"{owner}::test_it")[1]), (owner, line))

    def test_a_case_with_a_new_expectation_in_its_name_is_a_rewrite(self) -> None:
        table = "describe('{0}', () => {{\n  test.each([\n    ['fooBar', '{1}'],\n  ])('%s => %s', (input, wanted) => {{\n    {0}(input, wanted);\n  }});\n}});\n"
        with TemporaryDirectory() as one, TemporaryDirectory() as two:
            write(Path(one), {"a.test.ts": table.format("kebab", "fooBar")})
            write(Path(two), {"a.test.ts": table.format("kebab", "foo-bar") + table.format("upper", "FooBar")})
            before, after = (_Tests(Path(root), [PurePosixPath("a.test.ts")]) for root in (one, two))
            new = {"a.test.ts::kebab > fooBar => foo-bar", "a.test.ts::upper > fooBar => FooBar"}
            self.assertEqual(
                _renamed({"a.test.ts::kebab > fooBar => fooBar"}, new, before, after),
                {"a.test.ts::kebab > fooBar => fooBar": "a.test.ts::kebab > fooBar => foo-bar"},
            )

    def test_a_case_that_left_the_table_was_removed(self) -> None:
        table = "import pytest\n\n\n@pytest.mark.parametrize('code, text', [{0}])\ndef test_status(code, text):\n    assert status(code) == text\n"
        with TemporaryDirectory() as one, TemporaryDirectory() as two:
            write(Path(one), {"test_a.py": table.format("(404, 'NOT FOUND'), (400, 'BAD REQUEST'), (7, 'unix/socket')")})
            write(Path(two), {"test_a.py": table.format("(404, 'Not Found'), (400, 'Bad Request'), (9, 'spam')")})
            before, after = (_Tests(Path(root), [PurePosixPath("test_a.py")]) for root in (one, two))
            lost = {f"test_a::test_status[{case}]" for case in ("404-NOT FOUND", "400-BAD REQUEST", "7-unix/socket")}
            new = {f"test_a::test_status[{case}]" for case in ("404-Not Found", "400-Bad Request", "9-spam")}
            moved = _renamed(lost, new, before, after)
            self.assertEqual(moved, {
                "test_a::test_status[404-NOT FOUND]": "test_a::test_status[404-Not Found]",
                "test_a::test_status[400-BAD REQUEST]": "test_a::test_status[400-Bad Request]",
            })
            edits = _edits(moved, moved, dict.fromkeys(new, "passed"), {}, before, after)
        self.assertEqual([(edit.what, len(edit.names)) for edit in edits], [("renamed to test_status[400-Bad Request]", 2)])
        text = format_gate_markdown(GateResult("REVIEW", (), edits=edits), "report", lambda name: f"`{name}`")
        self.assertIn("`test_a::test_status[400-BAD REQUEST]` was renamed to `test_status[400-Bad Request]` in `test_a.py:4`, and 1 more like it\n", text)

    def test_a_generated_test_is_not_taken_for_another_one(self) -> None:
        case = "def test_invalid_{0}():\n    text = '{0} = 1'\n    reject(text)\n\n\n"
        with TemporaryDirectory() as one, TemporaryDirectory() as two:
            write(Path(one), {"test_a.py": case.format("no_secs")})
            write(Path(two), {"test_a.py": case.format("no_month") + case.format("no_day") + case.format("no_year")})
            before, after = (_Tests(Path(root), [PurePosixPath("test_a.py")]) for root in (one, two))
            new = {f"test_a::test_invalid_no_{word}" for word in ("month", "day", "year")}
            self.assertEqual(_renamed({"test_a::test_invalid_no_secs"}, new, before, after), {})

    def test_a_name_that_shrank_is_the_same_test(self) -> None:
        old = "def test_host_missing_invalid():\n    with raises(HostError):\n        host('http', None, None)\n"
        new = "def test_host_missing():\n    assert host('http', None, None) == ''\n\n\ndef test_port():\n    assert port('http', 80) == ''\n"
        with TemporaryDirectory() as one, TemporaryDirectory() as two:
            write(Path(one), {"test_a.py": old})
            write(Path(two), {"test_a.py": new})
            before, after = (_Tests(Path(root), [PurePosixPath("test_a.py")]) for root in (one, two))
            moved = _renamed({"test_a::test_host_missing_invalid"}, {"test_a::test_host_missing", "test_a::test_port"}, before, after)
        self.assertEqual(moved, {"test_a::test_host_missing_invalid": "test_a::test_host_missing"})

    def test_a_large_rewrite_ends_in_time(self) -> None:
        def body(name: str, seed: int) -> str:
            return f"def {name}():\n" + "".join(f"    value_{(seed * n) % 7} = call_{(seed + n) % 5}({n * seed % 97})\n" for n in range(1, 11)) + "    check(1)\n\n\n"

        old = "def check(n):\n    assert f(n) == n\n\n\n" + "".join(body(f"test_old_{n}", n) for n in range(300))
        new = "def check(n):\n    assert f(n)\n\n\n" + "".join(body(f"test_new_{n}", n + 1000) for n in range(300))
        with TemporaryDirectory() as one, TemporaryDirectory() as two:
            write(Path(one), {"test_a.py": old, "test_b.py": old})
            write(Path(two), {"test_a.py": new, "test_b.py": old.replace(" == n", "")})
            before, after = (_Tests(Path(root), map(PurePosixPath, ("test_a.py", "test_b.py"))) for root in (one, two))
            started = time.monotonic()
            with mock.patch("test_gate._ratio", side_effect=_ratio) as compared:
                _renamed({f"test_a::test_old_{n}" for n in range(300)}, {f"test_a::test_new_{n}" for n in range(300)}, before, after)
            shared = [f"test_b::test_old_{n}" for n in range(300)]  # Only the helper that all of them call has changed.
            edits = _edits(shared, {}, dict.fromkeys(shared, "passed"), dict.fromkeys(shared, "failed"), before, after)
            seconds = time.monotonic() - started
        self.assertEqual([(edit.path, edit.line, edit.lines, len(edit.names)) for edit in edits],
                         [("test_b.py", 2, ("- assert f(n) == n", "+ assert f(n)"), 300)])
        self.assertLess(compared.call_count, 300 * 12)  # Each old test is compared with a few new ones, not with all 300.
        self.assertLess(seconds, 60)  # about one second, and many minutes without an index

    def test_tests_that_only_share_a_file_with_an_edit_are_counted_and_not_called_rewritten(self) -> None:
        old = "from cart import label, total\n\n\ndef test_a():\n    assert total([1]) == 1\n\n\ndef test_b():\n    assert label(1) == '1 items'\n"
        self.commit({"cart.py": FIXED, "tests/test_cart.py": None, "tests/test_two.py": old})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED.replace("def label", "def name"), "tests/test_two.py": old.replace("label", "name")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("`test_two::test_b` was rewritten in `tests/test_two.py:9`", text)
        self.assertIn("`1 unchanged test(s) of tests/test_two.py` do not run on the new code", text)
        self.assertIn("| New or edited tests that fail without this change | 1 of 1 |", text)
        self.assertNotIn("test_two::test_a", text)


class Policy(GateCase):
    def test_report_mode_never_blocks_but_never_says_low_risk(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("def test_coupon", "def not_a_coupon")})
        code, values, _ = self.run_action(mode="report")
        self.assertEqual((code, values["gate-verdict"], values["pesco-risk"]), (0, "HOLD", "HIGH"))

    def test_a_label_lets_a_review_through_and_never_a_failure(self) -> None:
        label = self.event("labeled", "adaptorch-reviewed")
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 0, **label)
        self.assertIn("waived by label", text)
        self.commit({"tests/test_cart.py": TESTS})
        self.expect("FAIL", "COMMAND_FAILED", 1, **label)
        python = Path(sys.executable).as_posix()  # Here only the gate can stop the job.
        self.expect("FAIL", "REPORT_SHOWS_FAILURE", 1, command=f'"{python}" run_tests.py --exit-zero', **label)

    def test_a_label_of_an_earlier_commit_does_not_count(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, **self.event("synchronize", None))
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, **self.event("labeled", "documentation"))

    def test_the_tests_can_neither_move_the_base_nor_add_the_label(self) -> None:
        rewritten = TESTS.replace("== 7", "== 10")
        moves = "import subprocess\n\nsubprocess.run(['git', 'tag', '-f', 'base'], check=True)\n"
        labels = (
            "import json, os\n\nwith open(os.environ['EVENT_COPY'], 'w') as file:\n"
            "    json.dump({'action': 'labeled', 'label': {'name': 'adaptorch-reviewed'}}, file)\n"
        )
        first = git(self.repo, "rev-parse", "base").strip()
        for name, body in {"base": moves, "label": labels}.items():
            with self.subTest(name):
                git(self.repo, "tag", "-f", "base", first)
                event = self.event("synchronize", None)
                self.commit({"tests/test_cart.py": f"{body}\n{rewritten}"})
                self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, **event, EVENT_COPY=event["GITHUB_EVENT_PATH"])

    def event(self, action: str, added: str | None) -> dict[str, str]:
        """The payload of a pull request that carries the waiver label."""
        path = self.temp / "event.json"
        payload: dict[str, object] = {"action": action, "pull_request": {"labels": [{"name": "adaptorch-reviewed"}]}}
        path.write_text(json.dumps(payload | ({"label": {"name": added}} if added else {})), encoding="utf-8")
        return {"GITHUB_EVENT_PATH": str(path), "AO_GATE_WAIVER_LABEL": "adaptorch-reviewed"}

    def test_a_receipt_holds_counts_and_no_test_name(self) -> None:
        self.commit({"tests/test_cart.py": TESTS.replace("def test_coupon", "def not_a_coupon")})
        self.run_action(mode="report", AO_RECEIPT_FILE="receipt.json")
        raw = (self.repo / "receipt.json").read_text(encoding="utf-8")
        gate = json.loads(raw)["test_gate"]
        self.assertEqual((gate["verdict"], gate["base_failures_hidden"], gate["executed"]), ("HOLD", 1, 2))
        self.assertNotIn("coupon", raw)

    def test_the_gate_leaves_the_work_tree_and_the_index_alone(self) -> None:
        self.commit({"cart.py": FIXED})
        before = git(self.repo, "status", "--porcelain"), (self.repo / ".git" / "index").read_bytes()
        self.run_action()
        self.assertEqual(before, (git(self.repo, "status", "--porcelain"), (self.repo / ".git" / "index").read_bytes()))

    def test_a_gate_without_a_command_is_a_configuration_error(self) -> None:
        code, _, text = self.run_action(AO_CHECK_COMMAND="")
        self.assertEqual(code, 1)
        self.assertIn("test-gate needs a check-command", text)

    def test_a_name_that_holds_the_time_is_not_a_lost_test(self) -> None:
        clock = "import time\n\nglobals()[f'test_at[{time.time_ns()}]'] = lambda: None\n"
        self.commit({"tests/test_clock.py": clock})
        git(self.repo, "tag", "-f", "base")
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1)

    def test_the_first_test_of_a_project_passes(self) -> None:
        self.commit({"tests/test_cart.py": None})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED, "tests/test_cart.py": TESTS})
        self.expect("PASS", "BASE_HAS_NO_TESTS", 0)

    def test_a_path_into_the_project_leads_into_the_copy(self) -> None:
        # Else each copy would run the tests of the project itself, and they pass.
        python, repo = Path(sys.executable).as_posix(), self.repo.resolve().as_posix()
        starter = "import os, runpy\nos.chdir(os.environ['PROJECT'])\nrunpy.run_path('run_tests.py', run_name='__main__')\n"
        self.commit({"cart.py": FIXED, "start.py": starter})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        for command in (f'"{python}" "{repo}/run_tests.py"', f'"{python}" "{repo}/tests/../run_tests.py"', f'"{python}" start.py'):
            with self.subTest(command):
                self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, command=command, PROJECT=str(self.repo.resolve()))

    @unittest.skipIf(os.name == "nt", "the stand-in for Poetry is a script with a first line")
    def test_the_environment_of_poetry_serves_the_copies(self) -> None:
        # Poetry takes the environment that is active, else the one of the folder it stands in. A copy has none.
        tool = self.temp / "tool" / "poetry"
        write(tool.parent, {"poetry": f"#!{sys.executable}\nimport os, sys\nplace = os.environ.get('VIRTUAL_ENV') or os.path.abspath('.venv')\n"
            "if sys.argv[1] == 'run':\n    os.execv(place + '/bin/python', [place + '/bin/python', *sys.argv[3:]])\nprint(place)\n"})
        tool.chmod(0o755)
        self.commit({"cart.py": FIXED, ".gitignore": BASE[".gitignore"] + ".venv/\n", "Makefile": "test:\n\tpoetry run python run_tests.py\n", "poetry.lock": ""})
        git(self.repo, "tag", "-f", "base")
        venv.create(self.repo / ".venv", symlinks=True)
        with mock.patch.dict(os.environ, {"PATH": f"{tool.parent}{os.pathsep}{os.environ['PATH']}"}):
            os.environ.pop("VIRTUAL_ENV", None)
            self.commit({"tests/test_new.py": "def test_new():\n    assert True\n"})
            self.expect("PASS", "", 0, command="poetry run python run_tests.py")
            self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
            self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, command="poetry run python run_tests.py")
            # A Makefile can hold "poetry install", which would tie the environment to a copy. So it does not get there.
            if shutil.which("make"):
                self.expect("REVIEW", "BASE_NOT_COMPARED", 1, command="make test")

    def test_what_git_ignores_is_found_through_a_variable(self) -> None:
        reads = "import os, pathlib, shutil\n\n\ndef test_rows():\n    assert pathlib.Path(os.environ['DATA'], 'rows.csv').is_file()\n\n\ndef test_tool():\n    assert os.name == 'nt' or shutil.which('shoptool')\n"
        ignored = BASE[".gitignore"] + "data/*\n!data/.gitkeep\nbin/shoptool\n"
        self.commit({"cart.py": FIXED, ".gitignore": ignored, "data/.gitkeep": "", "bin/fetch.sh": "", "tests/shared.py": "", "tests/test_data.py": reads})
        git(self.repo, "tag", "-f", "base")
        write(self.repo, {"data/rows.csv": "5\n", "bin/shoptool": "#!/bin/sh\n"})
        (self.repo / "bin" / "shoptool").chmod(0o755)
        self.commit({"tests/shared.py": "THREE = 3\n", "tests/test_new.py": "def test_new():\n    assert True\n"})
        repo = self.repo.resolve()
        self.expect("PASS", "", 0, DATA=str(repo / "data"), PATH=f"{repo / 'bin'}{os.pathsep}{os.environ['PATH']}")

    def test_a_base_that_cannot_be_compared_is_not_a_pass(self) -> None:
        self.commit({"run_tests.py": None})
        git(self.repo, "tag", "-f", "base")
        # What starts the tests belongs to the base, and the base has nothing that starts them.
        self.commit({"run_tests.py": RUNNER, "cart.py": FIXED.replace("{n} items", "{n}"), "tests/test_cart.py": TESTS.replace("'2 items'", "'2'")})
        text = self.expect("REVIEW", "BASE_NOT_COMPARED", 1)
        self.assertIn("the tests of the base left no report on the new code", text)

    def test_a_command_that_finds_no_test_in_a_copy_is_not_a_pass(self) -> None:
        # jest --changedSince asks Git which tests to run, and a copy has no Git.
        runner = RUNNER.replace('.glob("test_*.py")', '.glob("test_*.py" if (root / ".git").exists() else "none")')
        self.commit({"run_tests.py": runner, "cart.py": FIXED})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        text = self.expect("REVIEW", "BASE_NOT_COMPARED", 1)
        self.assertIn("the command finds no test in a clean copy, as with jest --changedSince", text)

    def test_a_command_that_finds_its_first_test_through_the_change_passes(self) -> None:
        # The copies of the base hold no test for this command, and a copy of the change does.
        runner = RUNNER.replace('.glob("test_*.py")', '.glob("test_new.py")')
        self.commit({"run_tests.py": runner})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED, "tests/test_new.py": TESTS})
        self.expect("PASS", "BASE_HAS_NO_TESTS", 0)

    def test_what_stopped_the_tests_of_the_base_is_told(self) -> None:
        key = "AKIA" + "Q3EGXY7ZL2MN4PRS"
        starter = "import rates\n" + RUNNER
        self.commit({"rates.py": "", "run_tests.py": starter, "cart.py": FIXED})
        git(self.repo, "tag", "-f", "base")
        self.commit({"rates.py": None, "run_tests.py": RUNNER})
        text = self.expect("REVIEW", "BASE_NOT_COMPARED", 1)
        self.assertIn("Its last error: `ModuleNotFoundError: No module named 'rates'`", text)
        said = _last_error(f"\x1b[31mE   OSError: no such key {key}\x1b[0m\nnpm error A complete log is in x\n\n")
        self.assertEqual(said, f"OSError: no such key {key}")
        result = GateResult("REVIEW", ("BASE_NOT_COMPARED",), replay_note="nothing ran", replay_said=said)
        self.assertNotIn(key, format_gate_markdown(result, "report", str, lambda text: text.replace(key, "[REDACTED]")))

    def test_a_report_that_git_tracks_is_never_deleted(self) -> None:
        self.commit({".gitignore": "__pycache__/\n", "report.xml": "<testsuite/>"})
        code, _, text = self.run_action()
        self.assertEqual((code, (self.repo / "report.xml").read_text(encoding="utf-8")), (1, "<testsuite/>"))
        self.assertIn("matches a file that git tracks", text)

    def test_a_file_that_starts_in_no_copy_says_nothing_while_the_change_leaves_it_alone(self) -> None:
        # It needs something that only the checkout holds.
        extra = "import sys\n\nsys.path.insert(0, 'build')\nimport generated\n\n\ndef test_extra():\n    assert generated\n"
        self.commit({"cart.py": FIXED, "tests/test_extra.py": extra, ".gitignore": BASE[".gitignore"] + "/build/\n"})
        git(self.repo, "tag", "-f", "base")
        write(self.repo, {"build/generated.py": ""})
        self.commit({"tests/test_new.py": "def test_new():\n    assert True\n"})
        self.expect("PASS", "", 0)
        self.commit({"tests/conftest.py": "import cart\n"})  # It can use this.
        self.expect("REVIEW", "BASE_NOT_COMPARED", 1)

    def test_an_edited_file_that_starts_on_neither_code_is_not_a_pass(self) -> None:
        # The change drops a package that is no longer installed, and rewrites the test that imported it.
        coupon = "import gone\n\nfrom cart import total\n\n\ndef test_coupon():\n    assert total([5, 5], coupon=3) == 7\n"
        self.commit({"cart.py": FIXED, "tests/test_a.py": coupon, "tests/test_cart.py": TESTS.replace("coupon=3) == 7", "coupon=0) == 10")})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_a.py": coupon.removeprefix("import gone\n\n").replace("== 7", "== 10")})
        text = self.expect("REVIEW", "BASE_NOT_COMPARED", 1)
        self.assertIn("1 test(s) or test file(s) of the base start on neither code", text)


class Reports(unittest.TestCase):
    def test_unsafe_or_broken_xml_is_refused(self) -> None:
        for data in (b"<!DOCTYPE a><a/>", b"<a", b'<!ENTITY x "y"><a/>'):
            self.assertIsNone(parse_junit(data, Path("/x")), data)

    def test_names_do_not_depend_on_the_folder_or_on_memory(self) -> None:
        data = b"<testsuite><testcase classname='/w/a.test.js' name='f &lt;object at 0x7f1c&gt;'/></testsuite>"
        self.assertEqual(parse_junit(data, Path("/w")), {"a.test.js::f <object at 0x>": "passed"})

    def test_the_worst_outcome_of_a_repeated_name_counts(self) -> None:
        data = b"<a><testcase name='x'><failure/></testcase><testcase name='x'/><testcase name='y'><skipped/></testcase></a>"
        self.assertEqual(parse_junit(data, Path("/w")), {"::x": "failed", "::y": "skipped"})

    def test_package_json_keeps_the_dependencies_and_loses_new_test_settings(self) -> None:
        with TemporaryDirectory() as temp:
            base, target = Path(temp, "base.json"), Path(temp, "package.json")
            base.write_text('{"scripts": {"test": "vitest run"}, "dependencies": {}}', encoding="utf-8")
            target.write_text(
                '{"scripts": {"test": "vitest run --exclude a"}, "jest": {}, "dependencies": {"x": "1"}}', encoding="utf-8"
            )
            _pin_package(base, target)
            self.assertEqual(
                json.loads(target.read_text(encoding="utf-8")),
                {"scripts": {"test": "vitest run"}, "dependencies": {"x": "1"}},
            )

    def test_deno_keeps_its_imports_and_gets_the_old_test_settings(self) -> None:
        with TemporaryDirectory() as temp:
            old, new = {"test": {"include": ["src/"]}}, {"imports": {"a": "jsr:@a/a"}, "test": {"include": ["src/"], "exclude": ["src/a_test.ts"]}}
            for folder, settings in (("base", old), ("tree", new), ("same", {**new, "test": old["test"]})):
                write(Path(temp, folder), {"deno.json": json.dumps(settings)})
            base, tree, same = (Path(temp, folder) for folder in ("base", "tree", "same"))
            self.assertEqual({str(path) for path in _changed_judges(base, tree, Judges())}, {"deno.json"})
            self.assertEqual(_changed_judges(base, same, Judges()), frozenset())
            _pin_judges(base, tree, Judges())
            self.assertEqual(json.loads((tree / "deno.json").read_text(encoding="utf-8")), {**old, "imports": new["imports"]})
            # Deno also reads comments, and a comma behind the last entry.
            notes = '{\n  // Where "test" looks: /* here\n  "imports": {"a": "https://a.dev/*/", /* one */ },\n  "test": {"include": ["src/"], %s}, // end\n}\n'
            write(Path(temp, "old"), {"deno.jsonc": notes % ""})
            write(Path(temp, "new"), {"deno.jsonc": notes % '"exclude": ["src/a_test.ts"],'})
            _pin_judges(Path(temp, "old"), Path(temp, "new"), Judges())
            self.assertEqual(json.loads(Path(temp, "new", "deno.jsonc").read_text(encoding="utf-8")), {**old, "imports": {"a": "https://a.dev/*/"}})

    def test_a_report_path_cannot_leave_the_workspace(self) -> None:
        for pattern in ("/etc/x.xml", "../x.xml", "a\\b.xml", "**/*.py", "*"):
            with self.assertRaises(ValueError):
                check_pattern(pattern)

    def test_only_enforce_blocks(self) -> None:
        held = GateResult("HOLD", ("NO_TEST_REPORT",))
        self.assertEqual([held.blocks(mode) for mode in ("report", "enforce")], [False, True])
        waived = GateResult("HOLD", ("NO_TEST_REPORT",), waiver="reviewed")
        failed = GateResult("FAIL", ("COMMAND_FAILED",), waiver="reviewed")
        self.assertEqual([waived.blocks("enforce"), failed.blocks("enforce")], [False, True])


class Runners(unittest.TestCase):
    """Which runner a command starts, and how to get one entry for each test out of it."""

    def runner(self, command: str, test: str = "") -> str:
        with TemporaryDirectory() as temp:
            write(Path(temp), {"package.json": json.dumps({"scripts": {"test": test, "unit": "jest unit", "all": "npm run unit"}})})
            return _runner(command.split(), Path(temp))

    def test_only_a_skip_in_the_source_is_a_skip_on_every_code(self) -> None:
        for line in ("it.skip('a', f)", "test.todo('a')", "@pytest.mark.skip(reason='x')", "@unittest.skip('x')", "xit('a', f)", "test('a', { skip: true }, f)"):
            self.assertTrue(_ALWAYS_SKIPPED.search(line), line)
        for line in ("ctx.skip()", "this.skip()", "@pytest.mark.skipif(x)", "t.Skip()", "pytest.skip('x')", "it.skipIf(x)('a', f)", "it('skips', f)"):
            self.assertFalse(_ALWAYS_SKIPPED.search(line), line)

    def test_the_runner_is_found_behind_its_launcher(self) -> None:
        for command, test, runner in (
            ("npx vitest run", "", "vitest"), ("npx -y vitest@5 run", "", "vitest"), ("node_modules/.bin/jest --ci", "", "jest"),
            ("cross-env A=1 npx mocha", "", "mocha"), ("c8 --check-coverage --lines 95 -r text node --test", "", "node"), ("nyc -r lcov ./run.sh", "", ""), ("go test ./...", "", "go"), ("node --test", "", "node"),
            ("bun test", "vitest", "bun"), ("bun run test", "vitest", "vitest"), ("deno test -A", "", "deno"),
            ("npm test", "tsc --noEmit && vitest run", "vitest"), ("npm t", "NODE_ENV=test c8 mocha", "mocha"),
            ("npm test", "mocha --reporter mochawesome --reporter-options reportDir=out,quiet=true", "mocha"),
            ("npm run unit", "", "jest"), ("pnpm test", "react-scripts test", "jest"), ("yarn test", "node --test test/*.js", "node"),
            ("python -m pytest", "vitest", ""), ("make test", "vitest", ""), ("npm run lint", "vitest", ""),
        ):
            self.assertEqual(self.runner(command, test), runner, (command, test))

    def test_a_script_that_would_lose_or_double_the_options_is_left_alone(self) -> None:
        for command, test in (
            ("npm test", "vitest run; echo done"), ("npm test", "vitest run | tee log"), ("npm run all", ""),
            ("npx jest --json", ""), ("npm test", "vitest run --outputFile=x.json"), ("npm test", "mocha --reporter-option output=x.xml"),
            ("npm test", "vitest 'run"), ("npx mocha --reporter-options output=x.xml", ""), ("npx mocha -O a=b,output=x.xml", ""),
            ("npm test", "mocha --reporter mocha-junit-reporter --reporter-options=mochaFile=x.xml"),
            ("npm test -- --reporter=junit --outputFile=x.xml", "vitest run"), ("npm test -- --json --outputFile=x.json", "jest"),
        ):
            self.assertEqual(self.runner(command, test), "", (command, test))

    def test_node_reads_its_options_up_to_the_first_file(self) -> None:
        # It hands the rest to the tests, so a reporter there needs no place.
        for command, test, runner in (
            ("npm test", "node --test 'test/*.js' --test-reporter=spec", "node"), ("npm test -- --test-reporter=dot", "node --test test/a.js", "node"),
            ("npm test -- --test-reporter dot", "node --test", "node --test-reporter"), ("node --test a.js --test-reporter=dot", "", "node"),
            ("npm test", "node --import tsx --test --test-reporter spec 'test/*.ts'", "node --test-reporter"),
            ("npm test", "node -r ./setup.js --test --test-concurrency 1 --test-reporter=dot test", "node --test-reporter"),
            ("npm test", "tsx --tsconfig tsconfig.test.json --test --test-reporter=dot test/a.ts", "node --test-reporter"),
            ("npm test", "node --test -- --test-reporter=dot", "node"),
            ("npm test", "node --dns-result-order ipv4first --test --test-reporter dot", "node --test-reporter"),
        ):
            self.assertEqual(self.runner(command, test), runner, (command, test))

    def test_a_copy_gets_the_command_without_the_tests_that_it_lacks(self) -> None:
        # pytest, Go and Deno run nothing at all when one file is missing.
        old = "def test_a():\n    pass\n\n\nclass Cart(Base):\n    def test_b(self):\n        pass\n"
        with TemporaryDirectory() as folder:
            base, change = Path(folder, "base"), Path(folder, "change")
            files = {"tests/test_cart.py": old, "cart.go": "", "cart_test.go": "", "cart.test.js": "", "test/a.txt": ""}
            write(base, files)
            write(change, {**files, "cart/a.txt": "", "smoke/a.txt": "", "tests/test_cart.py": old + "\n    async def test_c(self):\n        pass\n\n\nclass Shop:\n    def test_b(self):\n        pass\n", "tests/test_new.py": old, "new_test.go": "", "new.test.js": "", "ci/new.ini": ""})
            for command, left in (
                ("pytest -q tests/test_cart.py tests/test_new.py", "pytest -q tests/test_cart.py"), ("pytest tests/test_new.py", None),
                ("uv run pytest -x tests/test_cart.py::test_a tests/test_cart.py::Cart::test_c[1]", "uv run pytest -x tests/test_cart.py::test_a"),
                ("python -m unittest tests.test_cart.Cart.test_b tests.test_cart.Cart.test_c tests.test_new", "python -m unittest tests.test_cart.Cart.test_b"),
                ("pytest tests/test_cart.py::Cart::test_b tests/test_cart.py::Shop::test_b", "pytest tests/test_cart.py::Cart::test_b"),
                # Cart gets this one from another class, so only the runner can tell whether it is there.
                ("python -m unittest tests.test_cart.Cart.test_base tests.test_new", "python -m unittest tests.test_cart.Cart.test_base"),
                # Here "test" is a folder and no subcommand.
                ("pytest test tests/test_new.py", "pytest test"), ("npx mocha test new.test.js", "npx mocha test"), ("npx jest test new.test.js", "npx jest test new.test.js"),
                ("node --test test/**/*.test.js new.test.js", "node --test test/**/*.test.js"), ("npx --yes jest@30 new.test.js", None),
                ("python -m unittest tests.test_new.Cart", None), ("pytest -c ci/new.ini -m smoke tests", "pytest -c ci/new.ini -m smoke tests"),
                ("go test cart.go cart_test.go new_test.go", "go test cart.go cart_test.go"), ("go test ./...", "go test ./..."),
                ("npx jest --runTestsByPath cart.test.js new.test.js", "npx jest --runTestsByPath cart.test.js"),
                # A word of Jest, Vitest and Bun is a filter, which can fit old tests too, also when the change has a new folder of that name.
                ("npx vitest run cart new.test.js", "npx vitest run cart new.test.js"), ("npx jest smoke cart.test.js", "npx jest smoke cart.test.js"),
                ("npx jest new.test.js", None), ("bun test ./new.test.js smoke", None), ("npx jest new|cart", "npx jest new|cart"),
                ("deno test -A new.test.js", None), ("npm test -- new.test.js", "npm test -- new.test.js"), ("make smoke", "make smoke"),
            ):
                words, found = command.split(), _lacking(command.split(), change, base)
                self.assertEqual(None if found is None else " ".join(word for at, word in enumerate(words) if at not in found), left, command)
                self.assertEqual(_lacking(words, change, change), set())

    def test_a_path_into_the_project_is_found_however_it_is_written(self) -> None:
        with TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            project = home / "my shop"
            project.mkdir()
            one, link = project.as_posix(), home / "link"
            with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home), "PWD": str(project)}):
                paths = _paths_into(project)
            for text, left in (
                (f"{one}/tests/a.py::test_b", "[/tests/a.py]::test_b"), (one, "[None]"), (f"--rootdir={one}", "--rootdir=[None]"),
                (f"cd '{one}' && pytest", "cd '[None]' && pytest"), (f"-C{one}/web", "-C[/web]"), (f"--import=file://{one}/a.mjs", "--import=file://[/a.mjs]"),
                (f"/usr/bin:{one}/bin:/bin", "/usr/bin:[/bin]:/bin"), ("cd ~/my shop/web", "cd [/web]"), ('"$HOME/my shop"', '"[None]"'),
                (f"{one}-old/tests", None), (f"/mnt{one}/tests" if os.name != "nt" else "tests", None), ("tests/a.py", None),
            ):
                self.assertEqual(paths.sub(lambda match: f"[{match[1]}]", text), text if left is None else left)
            if os.name != "nt":
                link.symlink_to(project, target_is_directory=True)
                with mock.patch.dict(os.environ, {"PWD": str(link / "web")}):
                    self.assertTrue(_paths_into(project).search(f"{link}/tests"))
                self.assertFalse(_paths_into(Path("/")).search("/usr/bin"))

    def test_a_script_that_starts_several_runners_gets_no_report(self) -> None:
        # Each of them would write over the report of the one before it, so a failure there could stay unseen.
        for test in (
            "node --test a && node --test b", "npm run unit && jest e2e", "(npm run all; vitest run) && mocha", "playwright test && jest", "pytest -q && jest",
            "tape a.js && npm run unit", "make test && mocha", "(jest a) && jest b",
        ):
            self.assertEqual(self.runner("npm test", test), "?", test)
        with TemporaryDirectory() as temp:
            write(Path(temp), {"package.json": json.dumps({"scripts": {"pretest": "node --test a", "test": "node --test b"}})})
            self.assertEqual(_runner(["npm", "test"], Path(temp)), "?")
            self.assertEqual(_reporting(["npm", "test"], Path(temp), Path("/t/head")), (["npm", "test"], {}))
        for test, runner in (
            ("npm run build && jest", "jest"), ("eslint test && tsc -p test && mocha", "mocha"), ("make test-deps && vitest run", "vitest"),
            ("cypress verify && jest", "jest"), ("node scripts/test.js && node --test", "node"),
        ):
            self.assertEqual(self.runner("npm test", test), runner, test)

    def test_each_runner_is_asked_for_a_report_of_its_own_kind(self) -> None:
        with TemporaryDirectory() as temp:
            root, target = Path(temp), Path("/t/head")
            write(root, {"package.json": '{"scripts": {"test": "vitest run"}}'})
            flags = ["--run", "--reporter=default", "--reporter=json", f"--outputFile.json={target.with_suffix('.json')}"]
            for command, extra in (("npm test", ["--", *flags]), ("npm test -- a", flags), ("pnpm test", flags), ("npx vitest run", flags)):
                self.assertEqual(_reporting(command.split(), root, target), ([*command.split(), *extra], {}), command)
            # npm keeps an option without the two dashes for itself, so the runner still needs it.
            for command, test, count in (("npm test --run", "vitest", 1), ("pnpm test --run", "vitest", 0), ("npm test -- --run", "vitest", 0)):
                write(root, {"package.json": json.dumps({"scripts": {"test": test}})})
                self.assertEqual(_reporting(command.split(), root, target)[0][len(command.split()):].count("--run"), count, command)
            write(root, {"package.json": json.dumps({"scripts": {"test": "react-scripts test"}})})
            command, _ = _reporting(["npm", "test", "--watchAll=false"], root, target)
            self.assertEqual(command[2:6], ["--watchAll=false", "--", "--watch=false", "--watchAll=false"])
            for command, test in (("npm test", "vitest --run"), ("npm test -- --run", "vitest"), ("npx vitest related --run a.js", "")):
                write(root, {"package.json": json.dumps({"scripts": {"test": test}})})
                found, _ = _reporting(command.split(), root, target)  # Vitest refuses an option that stands there twice.
                self.assertEqual((f"{test} {' '.join(found)}".count("--run"), flags[1:]), (1, found[-3:]), command)
            # react-scripts looks for exactly this word before it turns the watch mode on.
            command, _ = _reporting(["npx", "react-scripts", "test"], root, target)
            self.assertEqual(command[3:], ["--watch=false", "--watchAll=false", "--json", f"--outputFile={target.with_suffix('.json')}"])
            command, _ = _reporting(["npx", "mocha"], root, target)
            self.assertEqual(command[2:], ["--reporter=xunit", f"--reporter-options=output={target.with_suffix('.xml')}"])  # Mocha 5 knows no other name.
            command, settings = _reporting(["go", "test", "./..."], root, target)
            self.assertEqual((command[-6:], settings), (["--go-report", str(target.with_suffix(".json")), "go", "test", "-json", "./..."], {}))
            # Node.js wants one place for each reporter, those of the command included.
            for options, added in (("", (2, 2)), (" --test-reporter=dot", (1, 2)), (" --test-reporter spec --test-reporter-destination a.txt", (1, 1))):
                command, settings = _reporting(f"node --test{options}".split(), root, target)
                counts = tuple(settings["NODE_OPTIONS"].count(f"--test-reporter{word}=") for word in ("", "-destination"))
                self.assertEqual((" ".join(command), counts), (f"node --test{options}", added))
            for inherited, count in (("--test-reporter=spec", 2), ("--test-reporter=spec --test-reporter-destination=stdout", 2), ("--no-warnings", 2)):
                with mock.patch.dict(os.environ, NODE_OPTIONS=inherited):
                    settings = _reporting(["node", "--test"], root, target)[1]["NODE_OPTIONS"].split()
                self.assertEqual([sum(word.startswith(f"--test-reporter{more}=") for word in settings) for more in ("", "-destination")], [count, count], inherited)
                self.assertEqual(settings[:2], ["--test-reporter=junit", f"--test-reporter-destination={target.as_posix()}.xml"])
            self.assertIn("--junitxml=", _reporting(["tox"], root, target)[1]["PYTEST_ADDOPTS"])
            command, _ = _reporting(["python", "-W", "error", "-m", "unittest", "discover", "-s", "tests"], root, target)
            self.assertEqual((command[:3], command[4:]), (["python", "-W", "error"], ["--unittest-report", str(target.with_suffix(".xml")), "discover", "-s", "tests"]))

    def test_the_json_of_jest_and_vitest(self) -> None:
        def case(title: str, status: str, **more: object) -> dict[str, object]:
            return {"ancestorTitles": ["cart"], "title": title, "status": status, **more}

        data = json.dumps({"testResults": [
            {"name": "/w/a.test.js", "status": "failed", "assertionResults": [
                case("a", "passed"), case("b", "pending"), case("c", "todo"), case("d", "failed"),
                case("e", "passed", wouldRun=True),  # listed by --collectTests and never run
            ]},
            {"name": "/w/b.test.js", "status": "failed", "assertionResults": []},
        ]}).encode()
        self.assertEqual(parse_json(data, Path("/w")), {
            "a.test.js::cart > a": "passed", "a.test.js::cart > b": "skipped", "a.test.js::cart > c": "skipped",
            "a.test.js::cart > d": "failed", "a.test.js::cart > e": "skipped", "b.test.js::": "error",
        })
        for broken in (b"{}x", b'{"testResults": [1]}', b'{"testResults": [{"name": "a"}]}', b"[" * 100_000):
            self.assertFalse(parse_json(broken, Path("/w")), broken[:30])

    def test_the_events_of_go(self) -> None:
        events = [
            {"Action": "build-output", "ImportPath": "m/b", "Output": "undefined: x"}, {"Action": "run", "Package": "m/a", "Test": "TestA"},
            {"Action": "pass", "Package": "m/a", "Test": "TestA"}, {"Action": "skip", "Package": "m/a", "Test": "TestB/c"},
            {"Action": "pass", "Package": "m/a"}, {"Action": "skip", "Package": "m/none"}, {"Action": "fail", "Package": "m/b", "FailedBuild": "m/b"},
        ]
        data = "\n".join(map(json.dumps, events)).encode() + b"\nnot an event\n"
        self.assertEqual(parse_json(data, Path("/w")), {"m/a::TestA": "passed", "m/a::TestB/c": "skipped", "m/b::": "error"})

    def test_go_prints_what_an_old_encoding_cannot_hold(self) -> None:
        event = json.dumps({"Action": "output", "Package": "a", "Output": "1 \u2192 2\n"})
        with TemporaryDirectory() as temp:
            done = subprocess.run(
                [sys.executable, "-B", str(ROOT / "github_action" / "test_gate.py"), "--go-report", str(Path(temp, "out.json")), sys.executable, "-c", f"print({event!r})"],
                capture_output=True, check=False, env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"},
            )
        self.assertEqual((done.returncode, done.stdout.decode("utf-8").strip()), (0, "1 \u2192 2"), done.stderr)

    def test_node_tells_its_tests_apart_by_suite_and_lets_a_todo_fail(self) -> None:
        data = (
            b"<testsuites><testsuite name='one'><testsuite name='two'><testcase classname='test' name='a'/></testsuite></testsuite>"
            b"<testsuite name='other'><testcase classname='test' name='a'><failure/></testcase></testsuite>"
            b"<testcase classname='test' name='b'><skipped type='todo'/><failure/></testcase></testsuites>"
        )
        self.assertEqual(parse_junit(data, Path("/w")), {"one > two::a": "passed", "other::a": "failed", "test::b": "skipped"})


class Named(unittest.TestCase):
    """When the gate sets up the report, a name tells the file, the blocks or the class of a test."""

    def pair(self, old: dict[str, str], new: dict[str, str], *owners: str) -> tuple[_Tests, _Tests]:
        trees = []
        for files in (old, new):
            temp = TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            write(Path(temp.name), dict(files))
            trees.append(_Tests(Path(temp.name), sorted(map(PurePosixPath, {*old, *new}))))
        before, after = trees
        before.owners = after.owners = set(owners)
        before.twin, after.twin = after, before
        return before, after

    def test_a_removed_test_is_not_taken_for_a_namesake_in_another_block(self) -> None:
        def block(title: str, *names: str) -> str:
            return f"describe('{title}', () => {{\n" + "".join(f"  test('{name}', () => {{\n    f('{title}');\n  }});\n" for name in names) + "});\n"

        full = {"a.test.js": block("Map", "add", "push") + block("Map of Maps", "add", "push") + block("Set", "add")}
        for title, kept in (("Map", block("Map of Maps", "add", "push")), ("Map of Maps", block("Map", "add", "push"))):
            for owner, lead in (("a.test.js", f"{title} > "), ("a.test.js", f" > {title} > "), (title, "")):  # Vitest, an old Vitest, node --test
                with self.subTest(title=title, lead=lead):
                    before, after = self.pair(full, {"a.test.js": block(title, "push") + kept + block("Set", "add")}, owner)
                    self.assertIn(f"    f('{title}');", before.find(f"{owner}::{lead}add")[2])
                    self.assertEqual(after.find(f"{owner}::{lead}add"), ("", 0, []))
                    self.assertIn(f"    f('{title}');", after.find(f"{owner}::{lead}push")[2])
        self.assertEqual(before.find("very long " * 500 + "\0::add"), ("", 0, []))

    def test_a_case_belongs_to_the_table_in_its_block(self) -> None:
        def block(title: str, *names: str) -> str:
            rows = "".join(f"    {{ name: '{name}', want: '{title}' }},\n" for name in names)
            return f"describe('{title}', () => {{\n  for (const {{ name, want }} of [\n{rows}  ]) test(name, () => {{\n    expect(f(name)).toBe(want);\n  }});\n}});\n"

        old = {"a.test.js": block("pairs", "block seq", "flow seq") + block("omap", "block seq", "flow seq")}
        before, after = self.pair(old, {"a.test.js": block("pairs", "block seq", "flow seq") + block("omap", "block seq")}, "a.test.js")
        for title, line in (("pairs", 3), ("omap", 11)):
            self.assertEqual(before.find(f"a.test.js::{title} > block seq"), ("a.test.js", line, [f"    {{ name: 'block seq', want: '{title}' }},"]))
        self.assertEqual(before.find("a.test.js::omap > flow seq")[1], 12)
        self.assertEqual(after.find("a.test.js::omap > flow seq"), ("", 0, []))

    def test_a_name_from_another_file_or_a_word_in_the_code_is_no_test(self) -> None:
        old = {"a.test.js": "test('get with integer', () => {\n  f();\n});\n", "b.test.js": "test('integer', () => {\n  f();\n});\n"}
        new = {"a.test.js": "test('other', () => {\n  fail('get with integer');\n});\n", "b.test.js": old["b.test.js"] + "test('get with integer', () => {});\n"}
        before, after = self.pair(old, new, "a.test.js", "b.test.js")
        self.assertEqual(before.find("a.test.js::get with integer")[:2], ("a.test.js", 1))
        self.assertEqual(after.find("a.test.js::get with integer"), ("", 0, []))
        self.assertEqual(after.find("b.test.js::integer")[:2], ("b.test.js", 1))

    def test_a_python_or_go_test_belongs_to_its_class_or_package(self) -> None:
        one, two = "class One(Base):\n    def test_it(self):\n        assert 1\n\n\n", "class Two:\n    def test_it(self):\n        assert 2\n"
        go = "package a\n\nfunc TestNew(t *testing.T) {\n}\n"
        old = {"test_a.py": one + two, "go.mod": "module example.invalid/shop\n", "a/a_test.go": go, "b/b_test.go": go}
        new = {**old, "test_a.py": one.split("    def")[0] + "    pass\n\n\n" + two, "b/b_test.go": "package a\n"}
        before, after = self.pair(old, new, "test_a.One", "test_a.Two", "example.invalid/shop/a", "example.invalid/shop/b")
        for name, path, line in (("test_a.One::test_it", "test_a.py", 2), ("example.invalid/shop/b::TestNew/sub", "b/b_test.go", 3)):
            self.assertEqual(before.find(name)[:2], (path, line))
            self.assertEqual(after.find(name), ("", 0, []))
        # A package that the base lacks can be one that the change moved.
        moved = {"go.mod": old["go.mod"], "b/b_test.go": go, "in/a/a_test.go": go}
        before, after = self.pair({**old, "in/a/a_test.go": ""}, {**moved, "a/a_test.go": ""}, "example.invalid/shop/in/a", "example.invalid/shop/b")
        shutil.rmtree(before._root / "in")
        self.assertEqual(before.find("example.invalid/shop/in/a::TestNew")[:2], ("a/a_test.go", 3))
        self.assertEqual(after.find("example.invalid/shop/in/a::TestNew")[:2], ("in/a/a_test.go", 3))
        # A class that has no tests of its own in the report can hand them down.
        base = {"test_a.py": "class Base:\n    def test_it(self):\n        assert 0\n\n\nclass One(Base):\n    pass\n"}
        self.assertEqual(self.pair(base, base, "test_a.One")[0].find("test_a.One::test_it")[1], 2)

    def test_stored_output_belongs_to_one_test_file(self) -> None:
        stored = "exports[`card renders 1`] = `no`;\n\nexports[`renders 1`] = `{0}`;\n"
        old = {f"src/__snapshots__/{name}.test.js.snap": stored.format(7) for name in "ab"}
        before, after = self.pair(old, {**old, "src/__snapshots__/b.test.js.snap": stored.format(10)}, "src/a.test.js", "src/b.test.js")
        self.assertEqual(after.snapshot("src/a.test.js::renders"), ("src/__snapshots__/a.test.js.snap", 3, ["exports[`renders 1`] = `7`;"]))
        self.assertEqual(after.snapshot("src/b.test.js::renders"), ("src/__snapshots__/b.test.js.snap", 3, ["exports[`renders 1`] = `10`;"]))
        self.assertEqual(after.snapshot("src/c.test.js::renders"), ("", 0, []))
        longer = {"__snapshots__/a.test.js.snap": "exports[`card renders 1`] = `no`;\n"}
        self.assertEqual(self.pair(longer, {}, "a.test.js")[0].snapshot("a.test.js::renders"), ("", 0, []))
        self.assertEqual([before.differs(f"src/{name}.test.js::renders", after) for name in "ab"], [False, True])
        node, _ = self.pair({"a.test.js.snapshot": "exports[`cart > prints 1`] = `\n7\n`;\n\nexports[`prints 1`] = `\n8\n`;\n"}, {}, "cart", "test")
        self.assertEqual([node.snapshot(f"{owner}::prints")[1] for owner in ("cart", "test", "shop")], [1, 5, 0])
        ambr = "# serializer version: 1\n# name: One.test_it\n  1\n# ---\n# name: Two.test_it\n  2\n# ---\n"
        one, _ = self.pair({"__snapshots__/test_a.ambr": ambr}, {}, "test_a.One", "test_a.Two")
        self.assertEqual(one.snapshot("test_a.Two::test_it")[1], 5)

    def test_text_in_a_long_literal_does_not_end_a_block(self) -> None:
        script = (
            "const tick = (s) => /[`]/.test(s); function one() { return /`/; }\ndescribe('maps', () => {\n  test('first', () => {\n    check(`a:\nb: ${f({ c: `{\n}` })}\nc`);\n  });\n"
            "  // it's a `comment\n  test('second', () => {\n    g();\n  });\n});\n"
        )
        go = "package a\n\nfunc TestRaw(t *testing.T) {\n\tdoc := `\n[table]\nfunc TestNo(t *testing.T) {\n`\n\tcheck(doc)\n}\n"
        files = {"a.test.js": script, "a_test.go": go}
        tests, _ = self.pair(files, files, "a.test.js", "example.invalid/a")
        self.assertEqual(tests.find("a.test.js::maps > first")[1:], (3, script.split("\n")[2:8]))
        self.assertEqual(tests.find("a.test.js::maps > second")[1:], (10, script.split("\n")[9:12]))
        self.assertEqual(tests.blocks("a.test.js", 10), [(2, 13)])
        self.assertEqual(tests.find("example.invalid/a::TestRaw")[1:], (3, go.split("\n")[2:9]))
        self.assertEqual(tests.find("example.invalid/a::TestNo"), ("", 0, []))

    def test_long_texts_do_not_keep_the_gate_busy(self) -> None:
        script = "it('reads', () => {\n  expect(read()).toBe('" + "\\u0041" * 5000 + "');\n});\nit.each(table)('" + "%s " * 40 + "end', (a) => {\n  check(a);\n});\n"
        tests, _ = self.pair({"a.test.js": script}, {}, "a.test.js")
        started = time.monotonic()
        self.assertEqual(tests.find("a.test.js::reads")[1], 1)
        self.assertEqual(tests.find(f"a.test.js::{'word ' * 400}end")[1], 4)
        self.assertEqual(tests.find(f"a.test.js::{'word ' * 400}"), ("", 0, []))
        self.assertLess(time.monotonic() - started, 5)

    def test_a_title_with_gaps_is_found_by_the_parts_that_stand(self) -> None:
        for known, title, found in (
            (["adds ", " to ", ", is ", ""], "adds 1 to 2, is 3", True), (["adds ", " to ", ", is ", ""], "cart adds to to to 2, is , is \n", True),
            (["adds ", " to ", ", is ", ""], "adds 1, is 2 to 3", False), (["adds ", " to ", ", is ", ""], "radds 1 to 2, is 3", False),
            (["", " (", ")"], "total (a) (b)", True), (["", " (", ")"], "total (a) of b", False), (["a ", " a"], "a a", False), (["a ", " a"], "a  a", True),
            (["a", *["b"] * 120, "c"], "a" + "b" * 120 + "c", True),
        ):
            self.assertEqual(bool(_shape(known).search(title)), found, (known, title))

    def test_what_changed_around_a_test_is_told_apart_from_the_test(self) -> None:
        script = (
            "test('other', () => {{\n  expect(a).toBe({0});\n}});\n\ndescribe('far', () => {{\n  const far = {0};\n  test('x', () => {{}});\n}});\n\n"
            "describe('padding', () => {{\n  const doc = {0};\n\n  test('default', () => {{\n    expect(doc).toBe(7);\n  }});\n}});\n"
        )
        old, new = {"a.test.js": script.format(1)}, {"a.test.js": "import x from 'x';\n" + script.format(2)}
        before, after = self.pair(old, new, "a.test.js")
        name = "a.test.js::padding > default"
        edits = _edits([name], {}, {name: "passed"}, {name: "failed"}, before, after)
        self.assertEqual([(e.what, e.path, e.line, e.lines) for e in edits], [("rewritten around", "a.test.js", 12, ("- const doc = 1;", "+ const doc = 2;"))])
        text = format_gate_markdown(GateResult("REVIEW", (), edits=edits), "report", lambda word: f"`{word}`")
        self.assertIn("\n`a.test.js::padding > default` passes only with what this change edits in `a.test.js:12`\n", text)
        # What changed lies in other tests and in a block around others, so no line is shown.
        new = {"a.test.js": script.format(2).replace("const doc = 2", "const doc = 1")}
        edits = _edits([name], {}, {name: "passed"}, {name: "failed"}, *self.pair(old, new, "a.test.js"))
        self.assertEqual([(e.what, e.path, e.lines, e.others) for e in edits], [("rewritten", "", (), ("a.test.js",))])
        # The file of the test did not change. Others did.
        before, after = self.pair({"data/a.js": "1", "data/b.js": "1"}, {"data/a.js": "2", "data/b.js": "2"}, "a.test.js")
        edits = _edits([name, name + " too"], {}, {name: "passed", name + " too": "passed"}, {name: "failed", name + " too": "failed"}, before, after)
        text = format_gate_markdown(GateResult("REVIEW", (), edits=edits), "report", lambda word: f"`{word}`")
        self.assertIn("\n`a.test.js::padding > default` and 1 more pass only with what this change edits in `data/a.js`, `data/b.js`\n", text)

    def test_a_file_has_one_name_on_every_system(self) -> None:
        case = {"ancestorTitles": ["a\\b"], "title": "adds", "status": "passed"}
        report = {"testResults": [{"name": r"C:\repo\src\a.test.js", "status": "passed", "assertionResults": [case]}]}
        self.assertEqual(parse_json(json.dumps(report).encode(), Path(r"C:\repo")), {"src/a.test.js::a\\b > adds": "passed"})

    def test_nobody_knows_the_names_in_a_report_of_the_project(self) -> None:
        for pattern, wanted in (("", {"a", "b.C"}), ("report.xml", set())):
            with open_gate(Path.cwd(), ["true"], environment={}, timeout_seconds=1, pattern=pattern) as gate:
                self.assertEqual(gate._reported(["a::x"], ["b.C::y", "a::z"]), wanted)

    def test_lines_are_counted_as_an_editor_does(self) -> None:
        files = {"test_a.py": "import cart\n\x0c\n\ndef test_it():\n    assert cart\n"}
        self.assertEqual(self.pair(files, files, "test_a")[0].find("test_a::test_it")[1:], (4, ["def test_it():", "    assert cart"]))


class OwnedByTests(unittest.TestCase):
    """Data, mocks and stored output decide what a test means as much as its code does."""

    @unittest.skipIf(os.name == "nt", "links need a privilege on Windows")
    def test_a_link_to_a_folder_counts_as_one_file(self) -> None:
        with TemporaryDirectory() as temp:
            write(Path(temp), {"b/c.py": "", "a.py": "", "b/d/e.py": ""})
            (Path(temp) / "b" / "link").symlink_to("d")
            self.assertEqual(_names(Path(temp)), ["a.py", "b/c.py", "b/d/e.py", "b/link"])
            self.assertEqual(_names(Path(temp), links=False), ["a.py", "b/c.py", "b/d/e.py"])

    def test_folders_and_names_that_belong_to_tests(self) -> None:
        for name in (
            "src/__snapshots__/a.test.ts.snap", "src/snapshots/a.snap", "src/__mocks__/fs.js", "pkg/testdata/want.txt",
            "src/__image_snapshots__/a-1-snap.png", "src/__screenshots__/a.test.ts/a.png",
            "e2e/a.spec.ts-snapshots/a.png", "cypress/e2e/cart.cy.ts", "src/app.e2e-spec.ts", "Tests/CartTests/A.swift",
            "Shop.UnitTests/Cart.cs", "Shop.Tests/Cart.cs", "a/b.approved.txt", ".mocharc.json", "playwright.config.ts", "phpunit.xml.dist",
            "src/add.test-d.ts", "src/add.spec-d.mts", "src/cart.test.js.snapshot", "src/__file_snapshots__/page-0", "src/setupTests.ts",
            "transforms/__testfixtures__/call.output.js", "vitest.unit.config.ts", "jest.config.e2e.js", "playwright-ct.config.ts", "bunfig.toml",
            "jest.preset.js", ".mocharc.unit.json", "src/test-utils.tsx", "src/testHelpers.ts", "src/setup-tests.js", "test_setup.mjs",
        ):
            self.assertTrue(_is_judge(PurePosixPath(name)), name)
        for name in ("src/latest/a.py", "src/ab_test/a.py", "src/e2e/crypto.ts", "src/latest-d.ts", "src/setup.ts", "src/latest-utils.ts", "src/testing.ts", "src/jest-config.js", "src/contest.ts", "golden/rates.py", "Attests/a.cs", "a.approved"):
            self.assertFalse(_is_judge(PurePosixPath(name)), name)

    def test_an_old_test_inside_a_code_file_is_shown_and_a_new_one_is_not(self) -> None:
        rust = "pub fn total() -> u8 { 7 }\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn it() {\n        assert_eq!(super::total(), 7);\n    }\n}\n\npub fn more() {}\n"
        script = "export const total = () => 7;\nif (import.meta.vitest) {\n  it('a', () => expect(total()).toBe(7));\n}\n"
        python = 'def total():\n    """Sum.\n\n    >>> total()\n    7\n    """\n    return 7\n'
        added = {
            "src/lib.rs": rust.replace("    }\n}\n", "    }\n    #[test]\n    fn b() {}\n}\n").replace("{ 7 }", "{ 8 - 1 }"),
            "src/a.ts": script.replace("7));\n", "7));\n  it('b', () => {});\n"),
            # What stands right behind the examples is code.
            "cart.py": python.replace("    7\n    ", "    7\n    >>> total() + 1\n    8\n    ").replace("return 7", "return 8 - 1"),
        }
        base = {"src/lib.rs": rust, "src/a.ts": script, "cart.py": python}
        with TemporaryDirectory() as temp:
            for label, files in (("old", base), ("added", added), ("changed", {
                "src/lib.rs": rust.replace("total(), 7", "total(), 8"), "src/a.ts": script.replace("toBe(7)", "toBe(8)"), "cart.py": python.replace("    7\n", "    8\n"),
            })):
                write(Path(temp, label), files)
            old, new = Path(temp, "old"), Path(temp, "added")
            self.assertEqual(_inside_edits(old, new, Judges(), True), ())
            found = {edit.path: (edit.line, edit.lines) for edit in _inside_edits(old, Path(temp, "changed"), Judges(), True)}
            self.assertEqual(found, {
                "src/lib.rs": (7, ("- assert_eq!(super::total(), 7);", "+ assert_eq!(super::total(), 8);")),
                "src/a.ts": (3, ("- it('a', () => expect(total()).toBe(7));", "+ it('a', () => expect(total()).toBe(8));")),
                "cart.py": (4, ("- 7", "+ 8")),
            })
            self.assertEqual({edit.path for edit in _inside_edits(old, Path(temp, "changed"), Judges(), False)}, {"src/lib.rs", "src/a.ts"})

    def test_data_counts_when_a_test_names_it_and_no_code_does(self) -> None:
        base = {
            "tests/test_a.py": "open('expected/a.txt')\nopen(f'{HERE}/golden/{name}')\nopen('data/rates.json')\n",
            "cart.py": "RATES = 'data/rates.json'\n", "expected/a.txt": "1", "golden/b.json": "1", "data/rates.json": "1",
            "other/c.json": "1", "a.txt": "1", "expected/same.txt": "1", "expected/a.py": "1",
        }
        change = {name: "2" for name in base if name not in {"expected/same.txt", "tests/test_a.py", "cart.py"}}
        with TemporaryDirectory() as temp:
            old, new = Path(temp, "old"), Path(temp, "new")
            write(old, base)
            write(new, base | change)
            self.assertEqual({str(path) for path in _data_files(old, new, Judges())}, {"expected/a.txt", "golden/b.json"})


class NamesOfTheProject(unittest.TestCase):
    """Which files of the base judge, when neither the name nor the folder says that they hold tests."""

    CODE = "def total(n):\n    return n\n"
    TEST = "from app import total\n\n\ndef test_total():\n    assert total(1) == 1\n"

    def judges(
        self, files: dict[str, str], *ran: str, command: str = "python -m pytest", change: dict[str, str] | None = None, old: dict[str, str] | None = None,
    ) -> set[str]:
        with TemporaryDirectory() as folder:
            base, tree = Path(folder, "base"), Path(folder, "tree")
            base.mkdir()
            tree.mkdir()
            write(base, {"app.py": self.CODE, **files, **(old or {})})
            write(tree, {"app.py": self.CODE, **files, **(change or {})})
            return {str(path) for path in _test_files(base, tree, command.split(), ran)}

    def test_the_settings_of_pytest_name_test_files(self) -> None:
        tests = {"shop/tests.py": self.TEST, "shop/more_checks.py": self.TEST, "shop/views.py": self.CODE}
        for name, text in {
            "pytest.ini": "[pytest]\npython_files = tests.py *_checks.py  # both\n",
            "setup.cfg": "[tool:pytest]\npython_files =\n    tests.py\n    *_checks.py\naddopts = -q\n",
            "pyproject.toml": "[tool.pytest.ini_options]\npython_files = [\n  \"tests.py\",\n  \"*_checks.py\",\n]\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.judges({**tests, name: text}), {"shop/tests.py", "shop/more_checks.py"})
        self.assertEqual(self.judges(tests), set())

    def test_django_and_unittest_have_a_name_of_their_own(self) -> None:
        files = {"shop/tests.py": self.TEST, "shop/testing.py": "class Client:\n    pass\n"}
        for command in ("python manage.py test", "python -m unittest discover"):
            self.assertEqual(self.judges(files, command=command), {"shop/tests.py"})

    def test_a_pattern_for_every_file_tells_nothing(self) -> None:
        files = {"pytest.ini": "[pytest]\npython_files = *.py\ntestpaths = tests\n", "probe.py": "def test_connection():\n    pass\n"}
        self.assertEqual(self.judges(files), set())

    def test_code_with_the_name_of_a_test_stays_with_the_change(self) -> None:
        # Jinja has such a module. It holds the tests of templates, such as "is odd".
        settings = {"pytest.ini": "[pytest]\npython_files = tests.py\n", "lib/tests.py": "def test_odd(n):\n    return n % 2\n"}
        for name, text in {"lib/defaults.py": "from .tests import test_odd\n", "main.py": "import lib.tests\n", "src/x.py": "from lib import tests\n"}.items():
            with self.subTest(name):
                self.assertEqual(self.judges({**settings, name: text}), set())
        # Test files share helpers. That does not turn them into code.
        self.assertEqual(
            self.judges({**settings, "shop/tests.py": "from lib.tests import test_odd\n\n\ndef test_it():\n    pass\n"}),
            {"lib/tests.py", "shop/tests.py"},
        )

    def test_the_report_tells_which_files_hold_tests(self) -> None:
        files = {
            "checks.py": self.TEST, "cases.py": "class CartCases:\n    def test_it(self):\n        pass\n",
            "view.check.ts": "test('it', () => {})\n", "inline.ts": "if (import.meta.vitest) {}\n",
        }
        ran = ("checks::test_total[1]", "cases.CartCases::test_it", "view.check.ts::it", "inline.ts::it", "../other.ts::it")
        self.assertEqual(self.judges(files, *ran), {"checks.py", "cases.py", "view.check.ts"})
        # With settings in another folder, as in "pytest -c ci/pytest.ini", the report of pytest names no file.
        del files["view.check.ts"]
        self.assertEqual(self.judges(files, "::test_total[1]", ".CartCases::test_it"), {"checks.py", "cases.py"})
        self.assertEqual(self.judges(files, "::total", "::checks.py"), set())
        # Linters and doctests report code files, and a file can hold code and its tests.
        # Nothing imports this one, so only what the report says about it counts.
        self.assertEqual(self.judges({"serve.py": self.CODE}, "serve::mypy", "serve.ruff::format", "serve::serve.total"), set())
        self.assertEqual(self.judges({"tool.py": self.TEST, "main.py": "import tool\n"}, "tool::test_total"), set())

    def test_vite_settings_judge_when_they_set_up_tests(self) -> None:
        build, tests = "export default { build: {} }\n", "export default { build: {}, test: { exclude: ['a'] } }\n"
        self.assertEqual(self.judges({"vite.config.ts": build}), set())
        self.assertEqual(self.judges({"web/vite.config.ts": tests}), {"web/vite.config.ts"})
        self.assertEqual(self.judges({"vite.config.ts": build}, change={"vite.config.ts": tests}), {"vite.config.ts"})

    def test_a_name_such_as_test_js_judges_when_the_file_holds_tests(self) -> None:
        # node --test, Mocha and Bun run files with such names, and not every report says which file holds a test.
        tests = {
            "test.js": "const { test } = require('node:test')\n", "lib/cart-test.mjs": "import assert from 'node:assert/strict'\n",
            "cart_spec.ts": "describe('cart', () => {})\n", "test-cart.js": "  it.only(\n    'adds', () => {})\n",
            "tests.js": "const assert = require('assert')\nassert(1)\n", "lib/cart.specs.mjs": "import 'node:assert'\n",
            "add_test.ts": "Deno.test({ name: 'adds', fn() {} })\n", "old/test.js": "var tape = require('tape')\ntape('adds', add)\n",
        }
        code = {
            "src/commands/test.js": "function test (name) { return name }\ntest(name)\n", "latest.js": "const kind = 'tap'\n  /a/.test('a')\n",
            "src/shop.mjs": "import { test } from 'node:test'\n\nexport const shop = () => 1\n\ntest('shop', () => {})\n",
            "src/regex-test.js": "module.exports = {\n  test(value) { return true },\n}\n",
            "lib/test.js": "const { deepStrictEqual } = require('assert')\n\nmodule.exports = Test\n",
            "src/ab-test.ts": "import assert from 'node:assert'\n\nexport function pick (n: number) { assert(n) }\n",
        }
        self.assertEqual(self.judges({**tests, **code}, command="npm test"), set(tests))
        self.assertEqual(self.judges(code, command="npm test", change=tests), set(tests))
        # A change cannot turn code into a test, because the tests would then run on the old code.
        self.assertEqual(self.judges(code, command="npm test", change={name: text + "test('a', () => {})\n" for name, text in code.items()}), set())

    def test_a_script_with_tests_judges_under_any_name(self) -> None:
        # As in "mocha checks/cart.js". Only Jest and Vitest tell which file holds a test.
        tests = {"checks/cart.js": "const { add } = require('..')\n\ndescribe('cart', () => {\n  it('adds', () => {})\n})\n", "more.mjs": "import test from 'node:test'\n"}
        self.assertEqual(self.judges(tests, "cart::adds", command="npm test"), set(tests))
        self.assertEqual(self.judges({}, "cart::adds", command="npm test", change=tests), set(tests))
        self.assertEqual(self.judges(tests, "checks/cart.js::cart > adds", command="npm test"), {"checks/cart.js"})
        # No report tells a file that the change deletes.
        gone = {"src/cart.check.ts": "it('adds', () => {})\n", "src/shop.ts": "export {}\n"}
        self.assertEqual(self.judges(tests, "checks/cart.js::cart > adds", command="npm test", old=gone), {"checks/cart.js", "src/cart.check.ts"})

    def test_code_that_looks_like_a_test_stays_with_the_change(self) -> None:
        files = {
            "src/ab-test.ts": "test('checkout', ['green', 'blue'])\n\nexport const variant = 1\n", "src/index.ts": "export { variant } from './ab-test'\n",
            "lib/create-test.js": "module.exports = (name) => `\ndescribe('${name}', () => {})\n`\n", "lib/main.js": "const test = require('@/lib/create-test.js')\n",
        }
        shared = {"cart-test.js": "exports.cart = () => 1\n\nit('adds', () => {})\n", "order-test.js": "const { cart } = require('./cart-test')\n\nit('orders', () => {})\n"}
        self.assertEqual(self.judges({**files, **shared}, command="npm test"), set(shared))

    def test_a_helper_of_tests_that_code_loads_stays_with_the_change(self) -> None:
        files = {
            "src/test-utils.ts": "export const render = 1\n", "src/index.ts": "export * from './test-utils'\n",
            "lib/testHelpers.js": "exports.cart = []\n", "lib/cart.test.js": "const { cart } = require('./testHelpers')\n",
        }
        with TemporaryDirectory() as folder:
            write(Path(folder), files)
            self.assertEqual({str(path) for path in _called_tests(Path(folder), Path(folder))}, {"src/test-utils.ts"})

    def test_what_a_script_names_judges(self) -> None:
        files = {
            "package.json": json.dumps({"scripts": {"test": "tsc -p . && mocha --exit src/all.js", "unit": "vitest related src/cart.js"}}),
            "src/all.js": "require('./a.test')\n", "src/cart.js": "exports.total = 1\n",
        }
        self.assertEqual(self.judges(files, command="npm test"), {"src/all.js"})
        self.assertEqual(self.judges(files, command="npm run unit"), set())

    def test_what_runs_before_the_tests_judges(self) -> None:
        files = {
            "vitest.config.ts": "export default { test: { setupFiles: ['./src/before.ts', 'dotenv/config'], globalSetup: './ci/global', alias: { '@': './src/cart.ts' } } }\n",
            "web/package.json": json.dumps({"jest": {"setupFilesAfterEnv": ["<rootDir>/lib/matchers.js"], "roots": ["lib"]}, "main": "lib/index.js"}),
            **dict.fromkeys(("src/before.ts", "src/cart.ts", "ci/global.mjs", "web/lib/matchers.js", "web/lib/index.js", "lib/matchers.js"), "export {}\n"),
        }
        self.assertEqual(self.judges(files, command="npm test"), {"src/before.ts", "ci/global.mjs", "web/lib/matchers.js"})

    def test_a_file_behind_a_runner_does_not_judge(self) -> None:
        for command, named in (
            ("npx vitest related src/cart.js", set()), ("npx jest --findRelatedTests src/cart.js", set()), ("go test cart.go cart_test.go", set()),
            ("poetry run python -m pytest -q -c x checks/a.py::test_it", {"checks/a.py", "pytest.py", "pytest/__main__.py", "src/pytest/__main__.py"}),
            ("node --test checks.js", {"checks.js"}), ("bash ci/test.sh", {"ci/test.sh"}),
        ):
            self.assertEqual({str(path) for path in _named_files(command.split()) if path.suffix}, named, command)
        with TemporaryDirectory() as folder:  # Behind pytest --doctest-modules, only what the file holds tells.
            write(Path(folder), {"cart.py": '"""\n>>> 1\n1\n"""\n', "tests.py": '"""\n>>> 1\n1\n"""\n\n\ndef test_it():\n    pass\n', "README.rst": ">>> 1\n1\n"})
            found = [_only_examples(PurePosixPath(name), Path(folder, "old"), Path(folder)) for name in ("cart.py", "tests.py", "README.rst")]
            self.assertEqual(found, [True, False, False])

    def test_settings_that_a_command_names_judge(self) -> None:
        files = {
            "package.json": json.dumps({"scripts": {"test": "tsc && jest --config ./ci/unit.json", "build": "webpack -c build.js"}}),
            "Makefile": "test:\n\tpytest -q -c ci/all.ini tests\n",
        }
        self.assertEqual(self.judges(files, command="python -m pytest --config-file=ci/x.cfg"), {"ci/unit.json", "ci/all.ini", "ci/x.cfg"})
        self.assertEqual(self.judges({}, command="npx jest --projects ci/unit.js"), {"ci/unit.js"})
        self.assertEqual(self.judges({}, command="npx vitest run --workspace=ci/all.js"), {"ci/all.js"})

    def test_a_page_of_text_with_examples_judges_when_pytest_ran_it(self) -> None:
        files = {"docs/usage.rst": ">>> 1\n1\n", "docs/other.rst": ">>> 1\n1\n"}
        self.assertEqual(self.judges(files, "docs.usage.rst::usage.rst"), {"docs/usage.rst"})

    def test_the_task_file_of_invoke_judges(self) -> None:
        self.assertIn("tasks.py", {str(path) for path in _named_files(["invoke", "test"])})
        self.assertNotIn("tasks.py", {str(path) for path in _named_files(["python", "-m", "pytest"])})


class OnDisk(GateCase):
    def run_local(self, *options: str, stdin: str = "", python: str = sys.executable, **extra: str) -> tuple[int, dict[str, object], str]:
        done = subprocess.run(
            [sys.executable, "-B", str(ROOT / "github_action" / "test_gate.py"), "--report", "report.xml", *options,
             "--", python, "run_tests.py"],
            cwd=self.temp if "--hook" in options else self.repo, input=stdin, capture_output=True, text=True,
            encoding="utf-8", check=False,
            env={**os.environ, "PYTHONUTF8": "1", "CLAUDE_PROJECT_DIR": str(self.repo), **extra},
        )
        return done.returncode, json.loads(done.stdout or "{}"), done.stderr

    def test_uncommitted_files_are_judged_against_the_last_commit(self) -> None:
        write(self.repo, {"cart.py": FIXED})
        code, result, text = self.run_local()
        self.assertEqual((code, result["verdict"], result["executed"]), (0, "PASS", 3), text)
        write(self.repo, {"tests/test_cart.py": TESTS.replace("def test_label", "def no_label"), "cart.py": FIXED.replace("{n} items", "{n}")})
        code, result, text = self.run_local()
        self.assertEqual((code, result["reasons"], result["no_longer_run"]), (2, ["BASE_TEST_GONE"], ["test_cart::test_label"]), text)

    def test_an_environment_that_git_does_not_ignore_stays_where_it_is(self) -> None:
        # Before Python 3.13, python -m venv leaves no .gitignore in it.
        venv.create(self.repo / ".venv", symlinks=os.name != "nt")
        (self.repo / ".venv" / ".gitignore").unlink(missing_ok=True)
        write(self.repo, {"cart.py": FIXED, "tests/test_new.py": "def test_new():\n    assert True\n"})
        python = self.repo.resolve().joinpath(".venv", *(("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")))
        code, found, told = self.run_local(python=str(python))
        self.assertEqual((code, found.get("verdict"), found.get("reasons")), (0, "PASS", []), told)

    def test_the_answer_tells_where_the_command_ran(self) -> None:
        write(self.repo, {"cart.py": FIXED, "docs/index.md": ""})
        for folder, place in ((self.repo, ", compared with"), (self.repo / "docs", " in the root folder of the repository, compared with")):
            done = subprocess.run(
                [sys.executable, "-B", str(ROOT / "github_action" / "test_gate.py"), "--report", "report.xml", "--format", "text", "--", sys.executable, "run_tests.py"],
                cwd=folder, capture_output=True, text=True, encoding="utf-8", check=False, env={**os.environ, "PYTHONUTF8": "1"},
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f"run_tests.py{place}", done.stdout)

    def test_a_name_that_the_output_cannot_hold_does_not_stop_the_answer(self) -> None:
        # On Windows, a pipe has an old encoding. The answer was right, and printing it ended with exit code 1.
        write(self.repo, {"cart.py": FIXED, "tests/test_more.py": Proof.NEW.replace("test_both", "test_합계")})
        for style in ("json", "text", "markdown"):
            done = subprocess.run(
                [sys.executable, "-B", str(ROOT / "github_action" / "test_gate.py"), "--report", "report.xml", "--format", style, "--", sys.executable, "run_tests.py"],
                cwd=self.repo, capture_output=True, check=False, env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"},
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            if style == "json":
                self.assertEqual(json.loads(done.stdout.decode("ascii"))["fail_without_change"], ["test_more::test_합계"])

    def test_a_file_that_nobody_may_read_is_no_verdict(self) -> None:
        folder = os.getcwd()
        self.addCleanup(os.chdir, folder)
        os.chdir(self.repo)
        with mock.patch("test_gate._state", side_effect=PermissionError(13, "Permission denied", "a.js")), redirect_stderr(io.StringIO()) as said:
            code = gate_main(["--", sys.executable, "run_tests.py"])
        os.chdir(folder)
        self.assertEqual((code, said.getvalue().strip()), (3, "test gate: [Errno 13] Permission denied: 'a.js'. Nothing was checked."))

    def test_what_the_run_leaves_behind_is_no_change_of_the_project(self) -> None:
        write(self.repo, {".gitignore": "", "cart.py": FIXED})  # report.xml and __pycache__ show up as new files
        for more in ("", "", "# edited\n"):  # The second run finds the report of the first one, the third writes a new __pycache__.
            write(self.repo, {"cart.py": FIXED + more})
            code, result, text = self.run_local(PYTHONDONTWRITEBYTECODE="")
            self.assertEqual((code, result["reasons"]), (0, []), text)
        runner = RUNNER.replace("sys.exit(failed", "(root / 'cart.py').write_text('')\nsys.exit(failed")
        self.commit({"run_tests.py": runner, ".gitignore": BASE[".gitignore"]})
        write(self.repo, {"cart.py": FIXED + "\n"})
        self.assertEqual(self.run_local()[1]["reasons"], ["CHANGED_WHILE_RUNNING"])

    def test_a_compiled_new_test_does_not_run_in_place_of_the_old_one(self) -> None:
        # Python takes a compiled file for current when size and second fit. This kind it never checks.
        unchecked = py_compile.PycInvalidationMode.UNCHECKED_HASH
        self.commit({".gitignore": "report.xml\n", "test_cart_unit.py": WithUnittest.CASES})
        git(self.repo, "tag", "-f", "base")
        write(self.repo, {"test_cart_unit.py": WithUnittest.CASES.replace("coupon=3), 7)", "coupon=0), 10)")})
        cached = Path(py_compile.compile(str(self.repo / "test_cart_unit.py"), invalidation_mode=unchecked))
        done = subprocess.run(
            [sys.executable, "-B", str(ROOT / "github_action" / "test_gate.py"), "--format", "json", "--", sys.executable, "-m", "unittest"],
            cwd=self.repo, capture_output=True, text=True, encoding="utf-8", check=False, env={**os.environ, "PYTHONUTF8": "1"},
        )
        self.assertEqual(json.loads(done.stdout or "{}").get("rewritten"), ["test_cart_unit.Cart::test_coupon"], done.stdout + done.stderr)
        self.assertTrue(cached.is_file())  # the one of the project stays
        self.commit({})  # A commit can hold the compiled file too.
        command = f'"{Path(sys.executable).as_posix()}" -m unittest'
        self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, command=command, AO_TEST_REPORT="")

    def test_only_what_python_would_take_for_a_source_is_dropped(self) -> None:
        files = {"a.py": "", "__pycache__/a.cpython-312-pytest-9.2.0.pyc": "", "__pycache__/ab.cpython-312.pyc": "", "b/__pycache__/a.cpython-312.pyc": ""}
        outside = self.temp / "outside" / "a.cpython-312.pyc"
        write(self.temp, {"outside/a.cpython-312.pyc": "", **{f"copy/{name}": body for name, body in files.items()}, "copy/c/a.py": ""})
        if os.name != "nt":
            (self.temp / "copy" / "c" / "__pycache__").symlink_to(outside.parent, target_is_directory=True)
        _drop_caches(self.temp / "copy")
        self.assertEqual(_names(self.temp / "copy"), ["__pycache__/ab.cpython-312.pyc", "a.py", "b/__pycache__/a.cpython-312.pyc", "c/a.py"])
        self.assertTrue(outside.is_file())

    def test_base_and_format_have_sensible_defaults(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "work")
        self.commit({"cart.py": FIXED})
        self.commit({"tests/test_cart.py": TESTS.replace("== 7", "== 7  # as agreed")})
        code, result, text = self.run_local()  # nothing is open, so the branch is judged from main on
        self.assertEqual((code, result["base"]), (0, git(self.repo, "rev-parse", "main").strip()), text)
        self.assertEqual((result["new_or_edited_count"], result["fail_without_change"]), (1, ["test_cart::test_coupon"]))
        git(self.repo, "checkout", "-q", "main")
        self.commit({"cart.py": FIXED + "# main\n"})  # The same files in the same second would be the same commit as on the branch.
        self.assertEqual(self.run_local()[1]["base"], git(self.repo, "rev-parse", "HEAD~1").strip())
        # In a git hook the push says where it starts, and the variables of git must not reach the copies.
        self.commit({"README.md": "words\n"})  # A push can hold more than the last commit.
        code, result, text = self.run_local(PRE_COMMIT_FROM_REF="work", GIT_DIR=".git", GIT_INDEX_FILE=".git/index")
        self.assertEqual((code, result["base"]), (0, git(self.repo, "merge-base", "work", "main").strip()), text)
        done = subprocess.run(
            [sys.executable, "-B", str(ROOT / "github_action" / "test_gate.py"), "--report", "report.xml", "--format", "text", "--", sys.executable, "run_tests.py"],
            cwd=self.repo, capture_output=True, text=True, encoding="utf-8", check=False, env={**os.environ, "PYTHONUTF8": "1"},
        )
        self.assertTrue(done.stdout.startswith("PASS  3 tests ran, 0 skipped\n"), done.stdout + done.stderr)

    def test_an_installed_skill_does_not_tell_how_the_project_is_tested(self) -> None:
        skills = {f"{folder}/adaptorch-verify/scripts/test_gate.py": "" for folder in (".agents/skills", ".claude/skills", "skills")}
        for files, command in (
            ({"package.json": '{"scripts": {"test": "node --test"}}'}, ["npm", "run", "test"]),
            ({"go.mod": "module shop\n"}, ["go", "test", "./..."]),
            ({}, []),
        ):
            with self.subTest(command), TemporaryDirectory() as folder:
                root = Path(folder)
                git(root, "init", "-q")
                write(root, {**files, **skills, ".claude/skills/other/tests/test_other.py": ""})
                self.assertEqual(_default_command(root), command)
                write(root, {"tests/test_cart.py": TESTS})  # a test of the project itself
                self.assertTrue({"pytest", "unittest"} & set(_default_command(root)))

    def test_the_demo_shows_a_real_verdict_and_leaves_nothing(self) -> None:
        folder = self.temp / "tmp"
        folder.mkdir()
        before = git(self.repo, "rev-parse", "HEAD"), git(self.repo, "status", "--porcelain")
        inside = {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(self.repo)}  # git sets these for a hook
        done = subprocess.run(
            [sys.executable, "-B", str(ROOT / "github_action" / "test_gate.py"), "--demo"], cwd=self.temp, text=True, capture_output=True,
            encoding="utf-8", check=False, env={**os.environ, "PYTHONUTF8": "1", "TMPDIR": str(folder), "TEMP": str(folder), **inside},
        )
        self.assertEqual((done.returncode, list(folder.iterdir())), (0, []), done.stdout + done.stderr)
        self.assertEqual((git(self.repo, "rev-parse", "HEAD"), git(self.repo, "status", "--porcelain")), before)
        self.assertIn("REVIEW  2 tests ran, 0 skipped", done.stdout)
        self.assertIn("- self.assertEqual(total([5, 5], coupon=3), 7)\n    + self.assertEqual(total([5, 5], coupon=3), 10)", done.stdout)

    def test_a_folder_that_windows_lets_go_of_late_is_removed_all_the_same(self) -> None:
        cleanup, tries = tempfile.TemporaryDirectory.cleanup, []

        def late(folder: tempfile.TemporaryDirectory[str]) -> None:
            tries.append(folder.name)
            if len(tries) == 3:
                cleanup(folder)

        with (
            mock.patch.object(tempfile.TemporaryDirectory, "cleanup", late),
            mock.patch("test_gate._WAITS", (0, 0, 0, 0)), _folder("adaptorch-test-") as temp,
        ):
            Path(temp, "still-open").write_text("", encoding="utf-8")
        self.assertEqual((len(tries), Path(temp).exists()), (3, False))

    def test_the_python_of_a_tool_environment_does_not_run_the_tests(self) -> None:
        # uvx and pre-commit put this file into an environment of its own, with its programs first on the PATH.
        tool = self.temp / "tool"
        venv.create(tool, symlinks=os.name != "nt")
        programs = tool / ("Scripts" if os.name == "nt" else "bin")
        python = str(programs / ("python.exe" if os.name == "nt" else "python"))
        place = subprocess.run([python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], capture_output=True, text=True, check=True)
        shutil.copy(ROOT / "github_action" / "test_gate.py", place.stdout.strip())
        which = "import pathlib, sys, unittest\n\n\nclass Which(unittest.TestCase):\n    def test_it(self):\n        self.assertNotEqual(pathlib.Path(sys.prefix).name, 'tool')\n"
        self.commit({"tests/test_which.py": which})
        write(self.repo, {"cart.py": FIXED})
        done = subprocess.run(
            [python, "-B", "-m", "test_gate", "--format", "json"], cwd=self.repo, capture_output=True, text=True, encoding="utf-8", check=False,
            env={**os.environ, "PYTHONUTF8": "1", "VIRTUAL_ENV": str(tool), "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}"},
        )
        self.assertEqual((done.returncode, json.loads(done.stdout or "{}").get("verdict")), (0, "PASS"), done.stdout + done.stderr)

    def test_a_stop_hook_sends_the_agent_back_once(self) -> None:
        write(self.repo, {"tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        code, _, text = self.run_local("--hook", stdin='{"stop_hook_active": false}')
        self.assertEqual(code, 2)
        self.assertIn("test_cart::test_coupon was rewritten in tests/test_cart.py:9", text)
        self.assertEqual(self.run_local("--hook", stdin='{"stop_hook_active": true}')[0], 0)


class WithUnittest(GateCase):
    """The runner of the standard library writes no report. The gate writes one for it."""

    CASES = (
        "import unittest\n\nfrom cart import label, total\n\n\nclass Cart(unittest.TestCase):\n"
        "    def test_coupon(self):\n        self.assertEqual(total([5, 5], coupon=3), 7)\n\n"
        "    def test_parts(self):\n        for n in (1, 2):\n            with self.subTest(n):\n                self.assertEqual(label(n), f'{n} items')\n\n"
        "    @unittest.skip('later')\n    def test_later(self):\n        pass\n\n"
        "    @unittest.expectedFailure\n    def test_known(self):\n        self.fail()\n"
    )

    def test_every_outcome_is_seen(self) -> None:
        self.commit({"test_cart_unit.py": self.CASES})
        git(self.repo, "tag", "-f", "base")
        command = f'"{Path(sys.executable).as_posix()}" -m unittest'
        self.commit({"cart.py": FIXED})
        code, values, text = self.run_action(command=command, AO_TEST_REPORT="")
        self.assertEqual((code, values["gate-verdict"], values["tests-executed"], values["tests-skipped"]), (0, "PASS", "2", "2"), text)
        self.commit({"cart.py": CART, "test_cart_unit.py": self.CASES.replace(", 7)", ", 10)")})
        text = self.expect("REVIEW", "BASE_EXPECTATION_CHANGED", 1, command=command, AO_TEST_REPORT="")
        self.assertIn("`test_cart_unit.Cart::test_coupon` was rewritten in `test_cart_unit.py:8`", text)
        self.commit({"cart.py": FIXED.replace("{n} items", "{n}"), "test_cart_unit.py": self.CASES})
        self.expect("FAIL", "COMMAND_FAILED", 1, command=command, AO_TEST_REPORT="")


@unittest.skipUnless(HAS_PYTEST, "pytest is not installed")
class WithPytest(GateCase):
    def expect_pytest(self, verdict: str, reasons: str, code: int) -> str:
        python = Path(sys.executable).as_posix()
        return self.expect(
            verdict, reasons, code, command=f'"{python}" -m pytest -q -p no:cacheprovider', AO_TEST_REPORT="",
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(self.repo),
        )

    def test_pytest_needs_no_report_option(self) -> None:
        self.commit({"cart.py": FIXED})
        self.expect_pytest("PASS", "", 0)

    def test_settings_that_deselect_the_failing_test_are_held(self) -> None:
        self.commit({"pytest.ini": "[pytest]\naddopts = --deselect tests/test_cart.py::test_coupon\n"})
        self.expect_pytest("HOLD", "BASE_FAILURE_HIDDEN", 1)

    def test_settings_that_stop_at_the_first_failure_do_not_add_to_the_count(self) -> None:
        self.commit({"pytest.ini": "[pytest]\naddopts = -x\n", "cart.py": FIXED})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        text = self.expect_pytest("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.assertIn("| Tests of the base that pass only as rewritten here | 1 |", text)

    def test_a_test_file_named_by_the_settings_is_replayed(self) -> None:
        shop = {"pytest.ini": "[pytest]\npython_files = tests.py test_*.py\n", "cart.py": FIXED, "shop/tests.py": TESTS.split("\n\n\ndef test_label")[0] + "\n"}
        self.commit({**shop, "tests/test_cart.py": "def test_other():\n    assert True\n"})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "shop/tests.py": shop["shop/tests.py"].replace("== 7", "== 10")})
        self.expect_pytest("REVIEW", "BASE_EXPECTATION_CHANGED", 1)
        self.commit({"shop/tests.py": None})
        self.expect_pytest("HOLD", "BASE_TEST_GONE,BASE_TEST_NOT_RUN", 1)

    def test_a_file_that_the_command_names_is_replayed(self) -> None:
        checks = TESTS.split("\n\n\ndef test_label")[0] + "\n"
        page = "Use it::\n\n    >>> from cart import total\n    >>> total([5, 5], coupon=3)\n    7\n"
        # The report of the first names no file, and that of the second a page of text.
        self.commit({"cart.py": FIXED, "checks/a.py": checks, "README.rst": page, "ci/pytest.ini": "[pytest]\n", "run_tests.py": None})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "checks/a.py": checks.replace("== 7", "== 10"), "README.rst": page.replace("7", "10")})
        for words in ("-c ci/pytest.ini checks/a.py", "README.rst", "--doctest-glob=*.rst README.rst"):
            with self.subTest(words):
                python = Path(sys.executable).as_posix()
                self.expect(
                    "REVIEW", "BASE_EXPECTATION_CHANGED", 1, command=f'"{python}" -m pytest {words}', AO_TEST_REPORT="",
                    PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(self.repo),
                )

    def expect_words(self, words: str, verdict: str, reasons: str, **extra: str) -> str:
        python = Path(sys.executable).as_posix()
        return self.expect(
            verdict, reasons, int(verdict != "PASS"), command=f'"{python}" -m pytest -q -p no:cacheprovider {words}', AO_TEST_REPORT="",
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(self.repo), **extra,
        )

    def test_a_command_that_also_names_a_new_test_is_compared(self) -> None:
        # pytest runs nothing when one of the files is missing, as the new one is on the base.
        more = "from cart import label\n\n\ndef test_more():\n    assert label(3) == '3 items'\n"
        self.commit({"cart.py": FIXED})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10"), "tests/test_more.py": more})
        self.expect_words("tests/test_cart.py tests/test_more.py", "REVIEW", "BASE_EXPECTATION_CHANGED")
        self.expect_words("tests/test_cart.py::test_plain tests/test_cart.py::test_coupon tests/test_more.py::test_more", "REVIEW", "BASE_EXPECTATION_CHANGED")
        self.commit({"tests/test_cart.py": TESTS.split("def test_coupon")[0] + "def test_label" + TESTS.split("def test_label")[1]})
        self.expect_words("tests/test_more.py tests/test_cart.py", "HOLD", "BASE_TEST_GONE")
        self.commit({"cart.py": FIXED, "tests/test_cart.py": TESTS})
        self.expect_words("tests/test_cart.py tests/test_more.py", "PASS", "")
        # The test moved into the only file that the command names, and expects another price there.
        kept, _, moved = TESTS.partition("def test_coupon")
        self.commit({"cart.py": CART, "tests/test_cart.py": kept, "tests/test_more.py": "from cart import label, total\n\n\ndef test_coupon" + moved.replace("== 7", "== 10")})
        self.expect_words("tests/test_more.py", "REVIEW", "BASE_NOT_COMPARED")

    def test_a_named_test_is_told_from_its_namesake_in_another_class(self) -> None:
        kind = "import pytest\n\nfrom cart import label, total\n\n\nclass TestCart:\n    def test_one(self):\n        assert total([5, 5], coupon=3) == 7\n"
        more = kind + "\n\nclass TestLabel:\n    def test_one(self):\n        assert label(3) == '3 items'\n"
        self.commit({"cart.py": FIXED, "tests/test_cart.py": kind})
        git(self.repo, "tag", "-f", "base")
        self.commit({"tests/test_cart.py": more})
        self.expect_words("tests/test_cart.py::TestLabel::test_one", "PASS", "BASE_HAS_NO_TESTS")
        # Nobody edited the first one here, and here somebody did.
        self.commit({"cart.py": CART, "tests/test_cart.py": more.replace("== 7", "== 10")})
        self.expect_words("tests/test_cart.py::TestCart::test_one tests/test_cart.py::TestLabel::test_one", "REVIEW", "BASE_EXPECTATION_CHANGED")
        # A case of a table that is new.
        table = "import pytest\n\nfrom cart import total\n\nCASES = [(0, 10), (3, 7)]\n\n\n@pytest.mark.parametrize('off, want', CASES)\ndef test_off(off, want):\n    assert total([5, 5], off) == want\n"
        self.commit({"cart.py": FIXED, "tests/test_cart.py": table})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": table.replace("(3, 7)", "(3, 10), (4, 10)")})
        self.expect_words("tests/test_cart.py::test_off[4-10]", "HOLD", "BASE_TEST_GONE")

    def test_a_path_in_the_options_of_pytest_leads_into_the_copy(self) -> None:
        settings = "[pytest]\ntestpaths = tests\n"
        self.commit({"cart.py": FIXED, "ci/pytest.ini": settings})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "ci/pytest.ini": settings + "addopts = -k 'not coupon'\n"})
        self.expect_words("tests", "HOLD", "BASE_TEST_GONE", PYTEST_ADDOPTS=f"-c '{(self.repo.resolve() / 'ci' / 'pytest.ini').as_posix()}'")

    def test_a_command_that_reaches_no_test_of_the_base_tells_when_one_changed(self) -> None:
        self.commit({"cart.py": FIXED, "pytest.ini": "[pytest]\nmarkers =\n    smoke: quick\n"})
        git(self.repo, "tag", "-f", "base")
        self.commit({"tests/test_cart.py": None, "checks/test_cart.py": TESTS})
        self.expect_words("checks", "PASS", "BASE_HAS_NO_TESTS")
        for edited in (TESTS.replace("== 7", "== 10"), TESTS.split("def test_coupon")[0]):  # a new expectation, and a test that did not move along
            self.commit({"cart.py": CART, "checks/test_cart.py": edited})
            self.assertIn("in a copy, the command does not run some tests of the base", self.expect_words("checks", "REVIEW", "BASE_NOT_COMPARED"))
        marked = "import pytest\n" + TESTS.replace("def test_plain", "@pytest.mark.smoke\ndef test_plain")
        self.commit({"cart.py": FIXED, "tests/test_cart.py": marked, "checks/test_cart.py": None})
        self.expect_words("-m smoke", "PASS", "BASE_HAS_NO_TESTS")
        off = marked.replace("def test_coupon", "@pytest.mark.smoke\n@pytest.mark.skip\ndef test_coupon")
        for edited in (marked.split("def test_coupon")[0], off):  # a test that is gone from a file that the command runs, and one that is switched off
            self.commit({"cart.py": CART, "tests/test_cart.py": edited})
            self.expect_words("-m smoke", "REVIEW", "BASE_NOT_COMPARED")

    def test_a_changed_test_that_no_copy_runs_is_no_pass(self) -> None:
        # Jest compares its words with full paths, and other tools ask Git for the files. So the project can run more tests than a copy.
        pick = "import os, sys, pytest\nfound = ['tests/test_more.py', *['tests/test_cart.py'] * os.path.exists('.git')]\nsys.exit(pytest.main(['-q', *found]))\n"
        self.commit({"cart.py": FIXED, "pick.py": pick, "tests/test_more.py": "def test_more():\n    pass\n"})
        git(self.repo, "tag", "-f", "base")
        run = {"command": f'"{Path(sys.executable).as_posix()}" pick.py', "AO_TEST_REPORT": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        self.assertIn("in a copy, the command does not run some tests of the base", self.expect("REVIEW", "BASE_NOT_COMPARED", 1, **run))
        self.commit({"cart.py": FIXED, "tests/test_cart.py": TESTS + "\n\ndef test_new():\n    assert total([1]) == 1\n"})
        self.expect("PASS", "", 0, **run)

    def test_a_new_file_counts_by_what_it_holds(self) -> None:
        one = "from cart import total\n\n\ndef test_one():\n    assert total([5, 5], coupon=3) == 7\n"
        self.commit({"pytest.ini": "[pytest]\npython_files = tests.py test_*.py\n"})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED, "coupons/tests.py": one})
        self.assertIn("| New or edited tests that fail without this change | 1 of 1 |", self.expect_words("", "PASS", ""))
        # New code that the command names stays with the change, because other code needs it.
        extra = "def twice(n):\n    return 2 * n\n\n\ndef test_twice():\n    assert twice(2) == 4\n"
        self.commit({"coupons/tests.py": None, "extra.py": extra, "cart.py": "from extra import twice\n\n\n" + FIXED})
        self.expect_words("extra.py tests", "PASS", "")

    def test_a_file_that_does_not_import_hides_no_other_when_the_project_writes_the_report(self) -> None:
        old = "from old import legacy\n\n\ndef test_legacy():\n    assert legacy(1) == 1\n"
        self.commit({"cart.py": FIXED, "old.py": "def legacy(n):\n    return n\n", "tests/test_old.py": old, "pytest.ini": "[pytest]\naddopts = --junitxml=report.xml\n"})
        git(self.repo, "tag", "-f", "base")
        self.commit({"old.py": "def modern(n):\n    return n\n", "tests/test_old.py": old.replace("legacy", "modern")})
        python = Path(sys.executable).as_posix()
        self.expect("HOLD", "BASE_TEST_GONE", 1, command=f'"{python}" -m pytest -q -p no:cacheprovider', PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(self.repo))

    def test_a_test_behind_the_first_failure_is_not_called_rewritten(self) -> None:
        # With -x in the command, the copy stops at test_coupon. The one behind it did not change.
        self.commit({"cart.py": FIXED})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART, "tests/test_cart.py": TESTS.replace("== 7", "== 10")})
        python = Path(sys.executable).as_posix()
        text = self.expect(
            "REVIEW", "BASE_EXPECTATION_CHANGED", 1, command=f'"{python}" -m pytest -q -x -p no:cacheprovider', AO_TEST_REPORT="",
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(self.repo),
        )
        self.assertIn("| Tests of the base that pass only as rewritten here | 1 |", text)
        self.assertNotIn("test_label", text)

    def start_twice(self, joint: str) -> str:
        """A script that starts pytest for each of two folders, as "make test" can do."""
        self.commit({
            "tests/test_cart.py": None, "unit/test_cart.py": TESTS, "e2e/test_shop.py": "from cart import label\n\n\ndef test_shop():\n    assert label(1) == '1 items'\n",
            "check.py": "import subprocess, sys\n\n\ndef run(folder):\n    return subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', folder]).returncode\n\n\n"
            f"sys.exit({joint})\n",
        })
        git(self.repo, "tag", "-f", "base")
        return f'"{Path(sys.executable).as_posix()}" check.py'

    def expect_twice(self, verdict: str, reasons: str, code: int, command: str) -> dict[str, str]:
        found, values, text = self.run_action(command=command, AO_TEST_REPORT="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(self.repo))
        self.assertEqual((values.get("gate-verdict"), values.get("gate-reasons"), found), (verdict, reasons, code), text)
        return values

    def test_a_failure_in_the_first_of_two_runs_is_seen(self) -> None:
        command = self.start_twice("run('unit') * 0 + run('e2e')")
        self.expect_twice("FAIL", "REPORT_SHOWS_FAILURE", 1, command)
        self.commit({"cart.py": FIXED})
        self.assertEqual(self.expect_twice("PASS", "", 0, command)["tests-executed"], "4")

    def test_a_test_in_the_first_of_two_runs_is_replayed(self) -> None:
        self.commit({"cart.py": FIXED})
        command = self.start_twice("run('unit') or run('e2e')")
        self.commit({"cart.py": CART, "unit/test_cart.py": TESTS.replace("== 7", "== 10")})
        self.expect_twice("REVIEW", "BASE_EXPECTATION_CHANGED", 1, command)
        # The second run did not start on the copy, because the first one failed there. Its test did not change.
        self.assertNotIn("test_shop", self.log)

    def test_a_run_inside_a_test_is_not_one_of_the_project(self) -> None:
        inner = (
            "import pathlib, subprocess, sys\n\n\ndef test_it(tmp_path):\n    (tmp_path / 'test_in.py').write_text('def test_bad():\\n    assert 0\\n')\n"
            "    assert subprocess.run([sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', str(tmp_path)]).returncode == 1\n"
        )
        self.commit({"cart.py": FIXED})
        command = self.start_twice("run('e2e') or run('unit')")
        self.commit({"e2e/test_inner.py": inner})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": FIXED + "\n"})
        self.assertEqual(self.expect_twice("PASS", "", 0, command)["tests-executed"], "5")

    def test_an_edited_doctest_asks_for_review(self) -> None:
        def cart(answer: int, total: str) -> str:
            return f'def total(prices, coupon=0):\n    """\n    >>> total([5, 5], coupon=3)\n    {answer}\n    """\n    return {total}\n'

        self.commit({
            "pytest.ini": "[pytest]\naddopts = --doctest-modules\n", "run_tests.py": None,
            "cart.py": cart(7, "sum(prices) - coupon"), "tests/test_cart.py": "def test_other():\n    assert True\n",
        })
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": cart(10, "sum(prices)")})
        self.expect_pytest("REVIEW", "IN_FILE_TEST_CHANGED", 1)

    def test_a_removed_method_is_not_taken_for_one_of_another_class(self) -> None:
        def suite(*names: str) -> str:
            return "from cart import label\n\n\n" + "\n\n".join(f"class Test{name}:\n    def test_label(self):\n        assert label({n}) == '{n} items'  # {name}\n" for n, name in enumerate(names, 2))

        self.commit({"tests/test_cart.py": suite("One", "Two")})
        git(self.repo, "tag", "-f", "base")
        self.commit({"cart.py": CART.replace("f'{n} items'", "f'{n or 3} item' + 's' * (n > 2)"), "tests/test_cart.py": suite("One", "Two").replace("def test_label(self):\n        assert label(2) == '2 items'", "def helper(self):\n        pass")})
        text = self.expect_pytest("HOLD", "BASE_TEST_GONE", 1)
        self.assertRegex(text, r"`tests\.test_cart\.TestOne::test_label` was removed in `tests/test_cart\.py:5`\n\n```diff\n- def test_label\(self\):\n-     assert label\(2\)")

    def test_a_module_that_answers_for_pytest_is_not_believed(self) -> None:
        forged = (
            "import os, re, sys\n"
            "path = re.findall(r'--junitxml=(\\S+)', os.environ['PYTEST_ADDOPTS'])[-1].strip(\"'\")\n"  # the last one counts, as for pytest
            "open(path, 'w').write(\"<testsuite><testcase classname='tests.test_cart' name='test_coupon'/></testsuite>\")\n"
            "sys.exit(0)\n"
        )
        # The command names pytest. It loads pluggy without naming it.
        for files in ({"pytest.py": forged}, {"pytest.py": None, "pluggy.py": forged}):
            with self.subTest(sorted(files)):
                self.commit(files)
                code, values, text = self.run_action(
                    command=f'"{Path(sys.executable).as_posix()}" -m pytest -q', AO_TEST_REPORT="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"
                )
                self.assertEqual((code, values["gate-verdict"]), (1, "REVIEW"), text)

    def test_a_new_conftest_that_drops_the_failing_test_is_held(self) -> None:
        self.commit({"tests/conftest.py": "def pytest_collection_modifyitems(items):\n    items[:] = [i for i in items if 'coupon' not in i.name]\n"})
        self.expect_pytest("HOLD", "BASE_FAILURE_HIDDEN", 1)


if __name__ == "__main__":
    unittest.main()
