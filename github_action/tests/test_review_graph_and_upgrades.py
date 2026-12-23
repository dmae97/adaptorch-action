"""Regression tests for defects D1-D7, module coupling graph, CI hazards, secrets, and SARIF."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACTION_DIR = ROOT / "github_action"
ACTION_MAIN = ACTION_DIR / "main.py"

sys.path.insert(0, str(ACTION_DIR))

import git_diff  # noqa: E402
import pesco_lite  # noqa: E402
import pr_comment  # noqa: E402
import receipt  # noqa: E402
import review_graph  # noqa: E402
import sarif  # noqa: E402


def _init_repo(repo: Path) -> None:
    def g(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    g("init", "-b", "main")
    g("config", "user.email", "test@example.invalid")
    g("config", "user.name", "Test User")
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "base.py").write_text("VALUE = 1\n", encoding="utf-8")
    g("add", ".")
    g("commit", "-m", "initial")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _parse_outputs(path: Path) -> dict[str, str]:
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


class DefectRegressionAndUpgradeTest(unittest.TestCase):
    def test_d1_run_check_command_kills_silent_hanging_process_on_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            cmd = f'{Path(sys.executable).as_posix()} -c "import time; time.sleep(10)"'
            outcome = git_diff.run_check_command(Path(tmp), cmd, timeout_seconds=1)
            elapsed = time.monotonic() - started
            self.assertEqual(outcome.exit_code, 124)
            self.assertLess(elapsed, 3.5, f"expected timeout kill within 3.5s, got {elapsed:.2f}s")

    def test_d2_rename_consistency_and_sensitive_rename_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "src" / "old.py").write_text(
                "".join(f"x{i} = {i}\n" for i in range(20)),
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add old")
            _git(repo, "checkout", "-b", "feat/rename")
            (repo / "src" / "old.py").rename(repo / "src" / "new.py")
            (repo / "src" / "new.py").write_text(
                "".join(f"x{i} = {i}\n" for i in range(20)) + "x20 = 20\n",
                encoding="utf-8",
            )
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "rename with 1 line added")

            bundle = git_diff.collect_git_diff(repo, base_ref="main")
            self.assertEqual(bundle.changed_files, 1)
            self.assertEqual(bundle.additions, 1)
            self.assertEqual(bundle.deletions, 0)
            self.assertEqual(bundle.all_files[0].path, "src/new.py")

            _git(repo, "checkout", "-b", "feat/env-rename", "main")
            (repo / ".env").write_text("SECRET_LINE=1234567890\n", encoding="utf-8")
            _git(repo, "add", ".env")
            _git(repo, "commit", "-m", "seed env")
            base_sha = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=repo, text=True
            ).strip()
            (repo / ".env").rename(repo / "public.txt")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "rename env to public")
            env_bundle = git_diff.collect_git_diff(repo, base_ref=base_sha)
            self.assertGreaterEqual(env_bundle.total_secret_alerts, 1)
            self.assertTrue(
                any(a.rule == "sensitive-file-modified" and a.file == ".env" for a in env_bundle.secret_alerts),
                env_bundle.secret_alerts,
            )

    def test_d3_test_net_deletion_and_shallow_clone_escalate_from_single_pass(self) -> None:
        del_bundle = git_diff.GitDiffBundle(
            diff_text="",
            stat_text="- src/a.py (+5/-0)\n- tests/test_a.py (+0/-20)",
            base_ref="main",
            head_sha="a" * 40,
            changed_files=2,
            diff_bytes=10,
            diff_sha256="0" * 64,
            truncated=False,
            skipped_sensitive=0,
            additions=5,
            deletions=20,
            size_label="S",
            source_files=1,
            test_files=1,
            top_files=(
                git_diff.FileStat("src/a.py", 5, 0, False, "source"),
                git_diff.FileStat("tests/test_a.py", 0, 20, True, "test"),
            ),
            sensitive_files=(),
            secret_alerts=(),
            all_files=(
                git_diff.FileStat("src/a.py", 5, 0, False, "source"),
                git_diff.FileStat("tests/test_a.py", 0, 20, True, "test"),
            ),
            test_net_deletions=20,
        )
        adv_del = pesco_lite.evaluate_pesco_lite(del_bundle)
        self.assertEqual(adv_del.topology, pesco_lite.TOPOLOGY_SEQUENTIAL_CHECKLIST)
        self.assertEqual(adv_del.risk, pesco_lite.RISK_MEDIUM)
        self.assertIn("Net -20 test line(s)", adv_del.reason)

        shallow_bundle = git_diff.GitDiffBundle(
            diff_text="",
            stat_text="- src/a.py (+1/-0)",
            base_ref="HEAD",
            head_sha="a" * 40,
            changed_files=1,
            diff_bytes=10,
            diff_sha256="0" * 64,
            truncated=False,
            skipped_sensitive=0,
            additions=1,
            deletions=0,
            size_label="XS",
            source_files=1,
            test_files=1,
            top_files=(
                git_diff.FileStat("src/a.py", 1, 0, False, "source"),
                git_diff.FileStat("tests/test_a.py", 1, 0, True, "test"),
            ),
            sensitive_files=(),
            secret_alerts=(),
            all_files=(
                git_diff.FileStat("src/a.py", 1, 0, False, "source"),
                git_diff.FileStat("tests/test_a.py", 1, 0, True, "test"),
            ),
            shallow_clone=True,
        )
        adv_sh = pesco_lite.evaluate_pesco_lite(shallow_bundle)
        self.assertEqual(adv_sh.topology, pesco_lite.TOPOLOGY_SEQUENTIAL_CHECKLIST)
        self.assertEqual(adv_sh.risk, pesco_lite.RISK_MEDIUM)

    def test_d4_fail_on_zero_tests_retains_bridge_footer(self) -> None:
        b_zero = git_diff.GitDiffBundle(
            diff_text="",
            stat_text="- src/a.py (+5/-0)",
            base_ref="main",
            head_sha="a" * 40,
            changed_files=1,
            diff_bytes=10,
            diff_sha256="0" * 64,
            truncated=False,
            skipped_sensitive=0,
            additions=5,
            deletions=0,
            size_label="XS",
            source_files=1,
            test_files=0,
            top_files=(git_diff.FileStat("src/a.py", 5, 0, False, "source"),),
            sensitive_files=(),
            secret_alerts=(),
            all_files=(git_diff.FileStat("src/a.py", 5, 0, False, "source"),),
        )
        adv = pesco_lite.evaluate_pesco_lite(b_zero, fail_on_zero_tests=True)
        footer = pr_comment._pr_guard_bridge_footer(adv)
        self.assertIn("**Next step**", footer)
        self.assertIn("utm_campaign=pr_checks&utm_content=tests#github-review", footer)

    def test_d5b_fallback_diff_git_path_with_embedded_space_b_slash(self) -> None:
        header = "diff --git a/dir b/sub/mod.py b/dir b/sub/mod.py"
        self.assertEqual(git_diff._extract_diff_git_fallback_path(header), "dir b/sub/mod.py")

    def test_d6_duplicate_json_key_in_run_spec_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "outputs"
            out.touch()
            spec = root / "spec.json"
            spec.write_text(
                '{"subtasks":[{"id":"a","description":"one"}],"subtasks":[{"id":"b","description":"two"}]}',
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith("AO_")}
            env.update({
                "GITHUB_WORKSPACE": str(root),
                "GITHUB_OUTPUT": str(out),
                "AO_API_URL": "http://127.0.0.1:1",
                "AO_API_KEY": "ado_test_" + "1234567890abcdef",
                "AO_SPEC_FILE": "spec.json",
            })
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(ACTION_MAIN)],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("duplicate JSON keys", proc.stderr)

    def test_module_graph_waves_cycles_and_coupled_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _git(repo, "checkout", "-b", "feat/chain")
            for mod in ("core", "service", "api"):
                d = repo / "src" / mod
                d.mkdir(parents=True, exist_ok=True)
            (repo / "src" / "core" / "model.py").write_text("X = 1\n", encoding="utf-8")
            (repo / "src" / "service" / "logic.py").write_text(
                "from src.core import model\nY = model.X\n",
                encoding="utf-8",
            )
            (repo / "src" / "api" / "routes.py").write_text(
                "from src.service import logic\nfrom src.core import model\nZ = logic.Y + model.X\n",
                encoding="utf-8",
            )
            (repo / "tests").mkdir(exist_ok=True)
            (repo / "tests" / "test_all.py").write_text("assert True\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add 3-module coupled chain")

            bundle = git_diff.collect_git_diff(repo, base_ref="main")
            adv = pesco_lite.evaluate_pesco_lite(bundle, workspace=repo)
            assert adv.module_graph is not None
            self.assertEqual(adv.module_graph.coupling_density, 0.5)
            self.assertEqual(
                adv.module_graph.waves,
                (("src/core",), ("src/service",), ("src/api",)),
            )
            self.assertEqual(adv.module_graph.cycles, ())
            self.assertEqual(adv.topology, pesco_lite.TOPOLOGY_SEQUENTIAL_CHECKLIST)
            plan_json = adv.to_plan_payload()
            self.assertIn("module_graph", plan_json)

            _git(repo, "checkout", "-b", "feat/cycle", "main")
            for mod in ("alpha", "beta"):
                d = repo / "src" / mod
                d.mkdir(parents=True, exist_ok=True)
            (repo / "src" / "alpha" / "a.py").write_text(
                "from src.beta import b\nA = 1\n",
                encoding="utf-8",
            )
            (repo / "src" / "beta" / "b.py").write_text(
                "from src.alpha import a\nB = 2\n",
                encoding="utf-8",
            )
            (repo / "tests").mkdir(exist_ok=True)
            (repo / "tests" / "test_ab.py").write_text("assert True\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "circular import")

            cyc_bundle = git_diff.collect_git_diff(repo, base_ref="main")
            cyc_adv = pesco_lite.evaluate_pesco_lite(cyc_bundle, workspace=repo)
            assert cyc_adv.module_graph is not None
            self.assertEqual(cyc_adv.module_graph.cycles, (("src/alpha", "src/beta"),))
            self.assertEqual(cyc_adv.topology, pesco_lite.TOPOLOGY_SEQUENTIAL_CHECKLIST)
            self.assertEqual(cyc_adv.risk, pesco_lite.RISK_HIGH)
            self.assertIn("Circular dependency", cyc_adv.reason)

    def test_module_graph_js_relative_and_symlink_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            outside = Path(tmp) / "outside.py"
            outside.write_text("from src.alpha import a\n", encoding="utf-8")
            _git(repo, "checkout", "-b", "feat/js")
            (repo / "src" / "ui").mkdir(parents=True)
            (repo / "src" / "shared").mkdir(parents=True)
            (repo / "src" / "shared" / "util.ts").write_text("export const x = 1;\n", encoding="utf-8")
            (repo / "src" / "ui" / "view.ts").write_text(
                "import { x } from '../shared/util';\nexport const y = x;\n",
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "js modules")
            bundle = git_diff.collect_git_diff(repo, base_ref="main")
            graph = review_graph.build_module_graph(bundle, workspace=repo)
            self.assertEqual(graph.edges, (("src/ui", "src/shared"),))
            self.assertEqual(graph.waves, (("src/shared",), ("src/ui",)))
            self.assertIsNone(review_graph._safe_read_source(repo.resolve(), "../outside.py"))

    def test_ci_supply_chain_hazards_sarif_receipt_and_negative_control(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            wf_dir = repo / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            _git(repo, "checkout", "-b", "feat/ci-risky")
            (wf_dir / "risky.yml").write_text(
                "name: risky\n"
                "on:\n"
                "  pull_request_target:\n"
                "permissions: write-all\n"
                "jobs:\n"
                "  build:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - uses: actions/checkout@main\n"
                "      - run: echo \"${{ github.event.pull_request.title }}\"\n"
                "      - env:\n"
                "          SAFE_TITLE: ${{ github.event.pull_request.title }}\n"
                "        run: echo \"$SAFE_TITLE\"\n",
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add risky workflow")

            bundle = git_diff.collect_git_diff(repo, base_ref="main")
            rules = [h.rule for h in bundle.ci_hazards]
            self.assertCountEqual(
                rules,
                [
                    "workflow-pull-request-target",
                    "workflow-write-all-permissions",
                    "workflow-unpinned-mutable-ref",
                    "workflow-script-injection",
                ],
            )
            adv = pesco_lite.evaluate_pesco_lite(bundle, workspace=repo)
            self.assertEqual(adv.risk, pesco_lite.RISK_HIGH)
            self.assertEqual(adv.ci_hazards_count, 4)
            self.assertIn("4 supply-chain hazard(s)", adv.checks_summary() + " " + " ".join(c.detail for c in adv.checks))

            sarif_doc = sarif.build_sarif_log(bundle, adv)
            results = sarif_doc["runs"][0]["results"]
            self.assertTrue(all("partialFingerprints" in r for r in results))
            hazard_results = [r for r in results if r["ruleId"] == "adaptorch/ci-supply-chain-hazard"]
            self.assertEqual(len(hazard_results), 4)

            rec = receipt.build_zero_source_receipt(bundle, adv)
            self.assertTrue(receipt.verify_zero_source_receipt(rec))
            self.assertEqual(rec["counts"]["ci_hazards"], 4)

            md = pr_comment.format_pr_guard_markdown(bundle, pesco_advice=adv)
            self.assertIn("CI Supply-Chain Hazards", md)

            _git(repo, "checkout", "-b", "feat/ci-clean", "main")
            wf_dir.mkdir(parents=True, exist_ok=True)
            (wf_dir / "clean.yml").write_text(
                "name: clean\n"
                "on: pull_request\n"
                "permissions:\n"
                "  contents: read\n"
                "jobs:\n"
                "  build:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262\n"
                "      - env:\n"
                "          PR_TITLE: ${{ github.event.pull_request.title }}\n"
                "        run: echo \"$PR_TITLE\"\n",
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "clean workflow")
            clean_bundle = git_diff.collect_git_diff(repo, base_ref="main")
            self.assertEqual(clean_bundle.total_ci_hazards, 0)

    def test_vendor_and_entropy_secret_rules_with_clean_negative_controls(self) -> None:
        synthetic_secrets = {
            "stripe-webhook-secret": "whsec" + "_" + "A9b8C7d6E5f4G3h2I1j0K9l8M7n6",
            "supabase-token": "sbp" + "_" + "a1b2c3d4e5" * 4,
            "digitalocean-token": "dop_v1" + "_" + "0123456789abcdef" * 4,
            "xai-api-key": "xai" + "-" + "AbCdEf1234567890GhIjKlMnOpQrStUvWx",
            "sendgrid-api-key": "SG" + "." + "A1b2C3d4E5f6G7h8I9j0K1" + "." + "z9Y8x7W6v5U4t3S2r1Q0p9O8n7M6l5K4",
            "generic-high-entropy-secret": 'client_secret = "' + "Xq9!mK2#pL8@vR4$wT7&yZ1*nB5" + '"',
        }
        clean_lines = [
            'api_key = "your_placeholder_api_key_here"',
            'token = "example-dummy-token-value-123"',
            'secret = "550e8400-e29b-41d4-a716-446655440000"',
            'signing_key = "0123456789abcdef0123456789abcdef01234567"',
            'auth_key = "https://example.com/auth/callback"',
            'api_key = "${{ secrets.API_KEY }}"',
        ]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _git(repo, "checkout", "-b", "feat/secrets")
            content = "\n".join(
                f'VAL_{i} = "{val}"' if "client_secret" not in val else val
                for i, val in enumerate(synthetic_secrets.values())
            )
            (repo / "src" / "cfg.py").write_text(content + "\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "synthetic secrets")
            bundle = git_diff.collect_git_diff(repo, base_ref="main")
            found_rules = {a.rule for a in bundle.secret_alerts}
            for rule in synthetic_secrets:
                self.assertIn(rule, found_rules, found_rules)
            for raw in synthetic_secrets.values():
                secret_val = raw.split('"')[1] if '"' in raw else raw
                self.assertNotIn(secret_val, bundle.diff_text)

            _git(repo, "checkout", "-b", "feat/clean-cfg", "main")
            (repo / "src" / "cfg.py").write_text("\n".join(clean_lines) + "\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "clean config")
            clean_bundle = git_diff.collect_git_diff(repo, base_ref="main")
            self.assertEqual(clean_bundle.total_secret_alerts, 0, clean_bundle.secret_alerts)

    def test_main_emits_ci_hazards_output_and_sarif_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _init_repo(repo)
            wf = repo / ".github" / "workflows"
            wf.mkdir(parents=True)
            _git(repo, "checkout", "-b", "feat/wf-out")
            (wf / "ci.yml").write_text(
                "on: pull_request_target\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@main\n",
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "ci hazard")
            out = root / "outputs"
            out.touch()
            summary = root / "summary"
            env = {k: v for k, v in os.environ.items() if not k.startswith("AO_")}
            env.update({
                "GITHUB_WORKSPACE": str(repo),
                "GITHUB_OUTPUT": str(out),
                "GITHUB_STEP_SUMMARY": str(summary),
                "AO_DIFF_BASE_REF": "main",
                "AO_COMMENT_ON_PR": "false",
                "AO_SARIF_FILE": "out.sarif",
                "AO_RECEIPT_FILE": "out-receipt.json",
            })
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(ACTION_MAIN)],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            parsed_out = _parse_outputs(out)
            self.assertEqual(parsed_out["ci-hazards"], "2")
            self.assertIn("AdaptOrch CI Hazard", proc.stdout)
            sarif_doc = json.loads((repo / "out.sarif").read_text(encoding="utf-8"))
            for item in sarif_doc["runs"][0]["results"]:
                self.assertIn("primaryLocationLineHash", item["partialFingerprints"])
            rec_doc = json.loads((repo / "out-receipt.json").read_text(encoding="utf-8"))
            self.assertTrue(receipt.verify_zero_source_receipt(rec_doc))

    def test_a1_stateful_yaml_ci_hazards_and_safe_env_context(self) -> None:
        raw = "\n".join([
            "diff --git a/.github/workflows/sec.yml b/.github/workflows/sec.yml",
            "--- /dev/null",
            "+++ b/.github/workflows/sec.yml",
            "@@ -0,0 +1,16 @@",
            "+on: pull_request_target",
            "+permissions:",
            "+  contents: write",
            "+  id-token: write",
            "+jobs:",
            "+  build:",
            "+    runs-on: ubuntu-latest",
            "+    steps:",
            "+      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262",
            "+        with:",
            "+          ref: ${{ github.event.pull_request.head.sha }}",
            "+      - run: ${{ github.event.pull_request.title }}",
            "+      - uses: actions/github-script@60a0d83039c74a4aee543508d2ffcb1c3799cdea",
            "+        with:",
            "+          script: ${{ github.event.comment.body }}",
            "+      - env:",
            "+          SAFE_TITLE: ${{ github.event.pull_request.title }}",
            "+        run: echo \"$SAFE_TITLE\"",
        ]) + "\n"
        _, _, _, _, _, _, hazards = git_diff._analyze_and_filter_diff(raw, (), [])
        rules = [h.rule for h in hazards]
        self.assertEqual(rules.count("workflow-pull-request-target"), 1)
        self.assertEqual(rules.count("workflow-broad-write-permission"), 2)
        self.assertEqual(rules.count("workflow-pr-target-head-checkout"), 1)
        self.assertEqual(rules.count("workflow-script-injection"), 2)

        ctx_raw = "\n".join([
            "diff --git a/.github/workflows/env_ctx.yml b/.github/workflows/env_ctx.yml",
            "--- a/.github/workflows/env_ctx.yml",
            "+++ b/.github/workflows/env_ctx.yml",
            "@@ -1,4 +1,5 @@",
            " steps:",
            "   - env:",
            "       EXISTING: ok",
            "+      SAFE_BODY: ${{ github.event.issue.body }}",
            "     run: echo \"$SAFE_BODY\"",
        ]) + "\n"
        _, _, _, _, _, _, ctx_hazards = git_diff._analyze_and_filter_diff(ctx_raw, (), [])
        self.assertEqual(ctx_hazards, [])

    def test_a2_relative_dirs_rust_braced_mod_boundary_tests_and_downstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _git(repo, "checkout", "-qb", "feat/a2")
            for mod in ("core", "service", "api", "auth"):
                (repo / "src" / mod).mkdir(parents=True, exist_ok=True)
            (repo / "src" / "core" / "__init__.py").write_text("def exported_fn():\n    return 1\ndef _priv():\n    return 0\n", encoding="utf-8")
            (repo / "src" / "service" / "logic.py").write_text("from .. import core\n", encoding="utf-8")
            (repo / "src" / "api" / "mod.rs").write_text("use crate::{service, auth};\npub fn serve() {}\n", encoding="utf-8")
            (repo / "src" / "auth" / "mod.rs").write_text("pub fn check() {}\n", encoding="utf-8")
            (repo / "tests").mkdir(exist_ok=True)
            (repo / "tests" / "test_capital.py").write_text("def test_cap():\n    assert True\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "a2")

            bundle = git_diff.collect_git_diff(repo, base_ref="main")
            graph = review_graph.build_module_graph(bundle, workspace=repo)
            self.assertIn(("src/service", "src/core"), graph.edges)
            self.assertIn(("src/api", "src/service"), graph.edges)
            self.assertIn(("src/api", "src/auth"), graph.edges)
            by_mod = {row["module"]: row for row in graph.review_priority}
            self.assertTrue(by_mod["src/api"]["untested"])
            self.assertEqual(by_mod["src/core"]["downstream_count"], 2)
            self.assertEqual(by_mod["src/core"]["exported_symbols_count"], 1)
            self.assertEqual(by_mod["src/api"]["exported_symbols_count"], 1)

    def test_a3_streaming_raw_diff_truncates_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _git(repo, "checkout", "-qb", "feat/big")
            (repo / "src" / "big.txt").write_text(("z" * 79 + "\n") * 70_000, encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "big")
            raw_diff, truncated = git_diff._resolve_raw_diff(
                repo, range_args=["main...HEAD"], include_paths=()
            )
            self.assertTrue(truncated)
            self.assertLessEqual(len(raw_diff.encode("utf-8")), git_diff.MAX_RAW_DIFF_BYTES)

    def test_a4_base64_and_unquoted_entropy_secrets_with_redaction(self) -> None:
        positives = [
            'aws_secret_access_key = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYz9Ab8Cd1"',
            "API_SECRET: Xq9!mK2#pL8@vR4$wT7&yZ1*nB5",
            "CLIENT_SECRET=AbCdEf948271!@#GhIjKl736",
            'auth_key = "K9x!pQ2#contestWinner8@mL4$zV7"',
        ]
        negatives = [
            'private_key = "/etc/ssl/private/server_cert.pem"',
            'token = "src/auth/providers/oauth_token.py"',
            'auth_key = "https://example.com/auth/callback"',
            'api_key = "your_placeholder_api_key_here"',
        ]
        for line in positives:
            self.assertTrue(git_diff._detect_high_entropy_secret(line), line)
            redacted = git_diff.redact_secrets(line, ())
            self.assertIn("[REDACTED]", redacted, line)
        for line in negatives:
            self.assertFalse(git_diff._detect_high_entropy_secret(line), line)

    def test_a5_ci_hazard_cap_diff_integrity_notice(self) -> None:
        hazards = tuple(
            git_diff.CiHazard(".github/workflows/ci.yml", i + 1, "workflow-unpinned-mutable-ref")
            for i in range(25)
        )
        bundle = git_diff.GitDiffBundle(
            diff_text="",
            stat_text="- .github/workflows/ci.yml (+30/-0)",
            base_ref="main",
            head_sha="a" * 40,
            changed_files=1,
            diff_bytes=100,
            diff_sha256="0" * 64,
            truncated=False,
            skipped_sensitive=0,
            additions=30,
            deletions=0,
            size_label="S",
            source_files=0,
            test_files=0,
            top_files=(git_diff.FileStat(".github/workflows/ci.yml", 30, 0, False, "ci"),),
            sensitive_files=(),
            secret_alerts=(),
            all_files=(git_diff.FileStat(".github/workflows/ci.yml", 30, 0, False, "ci"),),
            ci_files=1,
            ci_paths=(".github/workflows/ci.yml",),
            ci_hazards=hazards,
            total_ci_hazards=30,
        )
        adv = pesco_lite.evaluate_pesco_lite(bundle)
        di = next(c for c in adv.checks if c.name == "diff-integrity")
        self.assertEqual(di.status, "WARN")
        self.assertIn("CI hazard list capped at 25; total 30", di.detail)
        sarif_doc = sarif.build_sarif_log(bundle, adv)
        self.assertTrue(
            any(r["ruleId"] == "adaptorch/diff-integrity" for r in sarif_doc["runs"][0]["results"])
        )
        md = pr_comment.format_pr_guard_markdown(bundle, pesco_advice=adv)
        self.assertIn("Showing first `25` of `30` CI hazard(s)", md)


if __name__ == "__main__":
    unittest.main()
