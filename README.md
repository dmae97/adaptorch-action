<h1 align="center">
  <a href="https://adaptorch.com"><img src="assets/adaptorch-logo.svg" alt="AdaptOrch logo" width="36" valign="middle"></a>
  &nbsp;AdaptOrch PESCO-LITE PR Guard
</h1>

<p align="center">
  <a href="https://adaptorch.com"><img src="assets/adaptorch-pesco-lite-hero.svg" alt="AdaptOrch PESCO-LITE — Zero-API-Key GitHub Action for AI Coding Agent PRs" width="100%"></a>
</p>

<p align="center">
  <a href="https://adaptorch.com/ai-pr-review/?utm_source=github&amp;utm_medium=action&amp;utm_campaign=pr_checks&amp;utm_content=docs#github-review"><strong>GitHub review checklist</strong></a>
  ·
  <a href="https://github.com/marketplace/actions/adaptorch-pesco-lite-pr-guard"><strong>GitHub Marketplace</strong></a>
  ·
  <a href="https://github.com/dmae97/Adaptorch-MCP/pull/32"><strong>Live Demo PR (#32)</strong></a>
  ·
  <a href="https://github.com/dmae97/Adaptorch-MCP"><strong>AdaptOrch MCP</strong></a>
  ·
  <a href="https://adaptorch.com/compare/ai-pr-review-tools/"><strong>Compare PR Tools</strong></a>
  ·
  <a href="https://adaptorch.com/pricing.txt"><strong>Pricing</strong></a>
  ·
  <a href="https://adaptorch.com/llms.txt"><strong>llms.txt</strong></a>
  ·
  <a href="https://arxiv.org/abs/2602.16873"><strong>Paper</strong></a>
</p>

<p align="center">
  <a href="https://github.com/dmae97/adaptorch-action/releases"><img alt="GitHub Release" src="https://img.shields.io/github/v/release/dmae97/adaptorch-action?style=flat-square&logo=github&color=141414"></a>
  <a href="https://github.com/dmae97/adaptorch-action/actions/workflows/ci.yml"><img alt="CI Status" src="https://img.shields.io/github/actions/workflow/status/dmae97/adaptorch-action/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white"></a>
  <img alt="Zero API Key and Zero BYOK" src="https://img.shields.io/badge/Zero_API_Key_%C2%B7_Zero_BYOK-100%25_Local-0f766e?style=flat-square">
  <img alt="SARIF 2.1.0 Code Scanning" src="https://img.shields.io/badge/SARIF-2.1.0-2563eb?style=flat-square">
  <img alt="Python 3.11 and 3.12" src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?style=flat-square&logo=python&logoColor=white">
  <a href="https://arxiv.org/abs/2602.16873"><img alt="arXiv 2602.16873" src="https://img.shields.io/badge/arXiv-2602.16873-b31b1b?style=flat-square&logo=arxiv&logoColor=white"></a>
</p>

**AdaptOrch PR Guard** is a GitHub Action that shows what a pull request did to its tests: how many really ran, which ones it hid or rewrote, and whether the new ones fail without the change. It also flags potential secrets, source edits without test changes, and workflow changes. It works on pull requests from developers and AI coding agents, runs on your runner and needs no AdaptOrch account, API key or model provider.

## Check that the tests really ran

![The job summary of a pull request that ran vitest -u. The test gate says REVIEW. It shows that the stored receipt was total: 7 and is now total: 10, and that the edited test does not fail without the change.](assets/test-gate-summary.svg)

An exit code of 0 says that a process ended well. It does not say that a test ran, that it is still the test you wrote, or that a new test shows anything. The test gate answers these questions on each pull request. The picture shows its answer to a change that overwrote a snapshot with `vitest -u`. The test run itself was green.

Save [this workflow](examples/adaptorch-test-gate.yml) as `.github/workflows/adaptorch-test-gate.yml` and set the install step and `check-command` for your project.

```yaml
      - uses: dmae97/adaptorch-action@v1.3.0
        with:
          comment-on-pr: 'false'
          check-command: npm test
          test-gate: report # enforce blocks the job
```

The gate compares with the base of the pull request. In a workflow of your own, set `fetch-depth: 0` in `actions/checkout`, as the linked one does. The runner needs Python 3.11 or newer.

| Question | How the gate finds out |
| --- | --- |
| Did the tests run at all? | It reads the outcome of each test. A run that skipped every test is no pass. |
| Did the change hide, skip or rewrite a test that would otherwise fail? | It runs the same command on the new code with the test files, snapshots and mocks of the base, and compares test by test. |
| Do the new tests show what the change does? | It runs the new and edited tests on the old code and counts those that fail there. `test-proof: 'false'` leaves this run out. |

**No setup for the usual runners.** pytest, `python -m unittest`, Vitest, Jest, `node --test`, Mocha, `bun test`, `deno test` and `go test` work as they are, also behind `npm test`, `pnpm test` or `yarn test` when the script ends with the runner and starts only this one. The gate turns the watch mode of Vitest and Jest off. For any other runner, write a JUnit file and name it in `test-report`. Do the same when the gate says that the command left no test report, for example because a script already names a report file or sets `NODE_OPTIONS` itself. The command then runs as it is, so it has to end by itself, as `vitest run` does.

Try it on your machine before you add it. This needs Git, Python 3.10+ and [uv](https://docs.astral.sh/uv/), and no account:

```sh
uvx --from git+https://github.com/dmae97/adaptorch-skills@v1.3.0 adaptorch-gate --demo
```

| Verdict | What it means | With `enforce` |
| --- | --- | --- |
| `PASS` | Tests ran, and every test of the base that passed on the base still passes | Job passes |
| `REVIEW` | Tests of the base fail on the new code and pass only as this change rewrote them. Or the base could not be compared | Job fails until someone with triage access adds the label `adaptorch-reviewed` |
| `HOLD` | No test ran. Or a test of the base no longer passes and this change no longer runs it | Same as `REVIEW` |
| `FAIL` | The command failed, or it exited 0 while its report shows a failed test | Job fails. No label helps |

For up to five tests in question the summary shows the file, the line, and the old next to the new source, and an annotation marks the line in the pull request. When the test itself is the same, it shows what changed around it, such as a helper or a `beforeEach`. If it cannot find that line, as with `.only` on another test, it names the changed files. How many new tests fail without the change never alters the verdict.

Start with `report`. It writes the verdict to the job summary, and the verdict alone never blocks. A failing `check-command` or a potential secret still fails the job. Move to `enforce` when the verdicts of your last pull requests make sense to you.

A failed job stops a merge only when the branch requires that job. Add `test-gate` as a required status check in a [ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets). For a private repository, rulesets need a paid GitHub plan.

The label counts for the commit it was added on. After a new push, remove it and add it again. The example workflow starts a run when a label changes. Another label on the same commit starts one too, and that run needs the waiver label added again.

**Which files count as tests.** Everything in a folder called `test`, `tests`, `__tests__`, `spec`, `specs`, `testdata`, `__mocks__`, `__fixtures__`, `__testfixtures__`, `__snapshots__`, `__file_snapshots__`, `__image_snapshots__` or `__screenshots__`, in a folder such as `Shop.Tests`, the usual file names of the runners above, helpers with a name such as `test-utils.js` or `setupTests.js`, stored snapshots, and the settings of the runners. The gate also takes the names in `python_files` from your pytest settings, such as the `tests.py` of a Django app, the files that your test report names, the setup files in the settings of Jest, Vitest and Playwright, and data files below the root folder that a test names and no code does. A script such as `cart-test.js` counts when it holds tests. Outside of these folders, a Python file or a helper that your code imports counts as code.

**What we measured, 2026-12-25.** We ran the gate on the last 20 code changes of 14 open source projects in Python, JavaScript and Go. None of them was used to make the rules for the verdicts. Of these 280 changes, 258 pass their own tests on our machine and could be judged. This was shortly before the last fixes of v1.3.0, which are not in the numbers.

- 18 of 258 got `REVIEW` or `HOLD`: 7%, with a 95% interval of 4% to 11%, and of 3% to 12% when whole projects are resampled. Each one was compared with its diff. Every time the change had altered, skipped or dropped a test of the base that fails on the new code. So this is how often a person has to look, not a count of bugs.
- The command ran 2.8 times per change on average, the first run included.
- 143 changes added or edited tests. In 122 of them at least one of these tests fails without the change.
- In 18 changes that we wrote to hide a failing test, `enforce` stopped 15, and v1.2.2 stopped 1. All 6 honest ones passed. Our own cases do not tell how often this happens in real projects.

Rates differ between projects. Earlier versions of the gate flagged 34 of 280 changes in another 14 projects (12%, interval 9% to 17%), and 12 of 49 in an app that takes AI-written pull requests (24%, 15% to 38%).

**What it misses.** These pass: code that recognizes the input of a test, product code that patches the test runner or its report from inside the test process or takes tests out of the run, and a `check-command` that runs only part of the suite. Tests that share a file with the code cannot run without it. When an old doctest, a Rust `mod tests` or an in-source test of Vitest changes, the gate says `REVIEW` and shows it. In other files of this kind the change goes unnoticed. Parts of the project that the tests load from an installation, such as npm workspaces or compiled extensions, stay at the new code in every run, so a new test can read as passing on the old code. A new test that needs a file that Git ignores can read as one that fails without the change. A new test that is skipped from the start passes too, but the summary names it. Protect `.github/workflows` with a CODEOWNERS rule, because a pull request can change the command itself. An agent whose token may edit labels can add the waiver label itself. A `PASS` covers only the tests that ran. It does not prove that the change is correct.

**What it runs.** Your tests, with your runner's permissions, as `check-command` does. AdaptOrch and GitHub tokens are removed from the environment first. New tests on the old code get at most three times the time of the first run (at least 60 seconds) and, on Linux, four times its memory (at least 2 GB), because a test of a repaired endless loop would hang there. Do not use it with `pull_request_target`.

**What it shows.** Up to 12 changed lines for each of 5 tests appear in the job summary and, unless `comment-on-pr` is `'false'`, in the pull request comment. When the tests of the base cannot start on the new code, the last error line of that run appears there too. Lines that look like credentials are redacted. SARIF and receipts hold places and counts, never source.

The [guide](https://github.com/dmae97/adaptorch-skills/blob/main/docs/test-gate.md) describes the steps, more limits, the pre-push hook and related tools.

## Add a read-only pull request check

Save [this workflow](examples/adaptorch-pr-guard.yml) as `.github/workflows/adaptorch-pr-guard.yml`. It uses a [pinned v1.2.0 release](https://github.com/dmae97/adaptorch-action/releases/tag/v1.2.0), full Git history and read-only contents permission.

```yaml
name: AdaptOrch PR Guard
on: [pull_request]
permissions:
  contents: read
jobs:
  guard:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: dmae97/adaptorch-action@877e349bb33ff952f2b407a1bbd4ae086ded8f5c # v1.2.0
        with:
          comment-on-pr: 'false'
```

1. Enable GitHub Actions and allow the two pinned actions in your repository. The runner needs Git and Python 3.11 or later.
2. Open a test PR that changes a source file without changing tests. Open **Actions → AdaptOrch PR Guard → Summary** and look for `test-coverage-touch` with status `WARN`. The job can still succeed.
3. Add a regression test to the same PR. Check that the test file count changes on the next run. Keep your test suite enabled in CI. This starter does not run tests or upload code to AdaptOrch.

[Read the GitHub review checklist](https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=docs#github-review) · [See a sample PR](https://github.com/dmae97/Adaptorch-MCP/pull/32)

## What should I do with a finding?

| Finding | Default behavior | Next step |
| --- | --- | --- |
| Potential credential or sensitive file | Fails the job | Inspect privately. Revoke exposed credentials and remove them from the change. |
| Source edits with no changed tests | Warns | Check relevant behavior and run tests. To require test edits, set `fail-on-zero-tests: 'true'`. |
| Workflow or Action edit | Warns | Review triggers, permissions and pinned revisions. |
| Large PR | Advises on review scope | Split the PR or configure a size gate with `max-pr-size`. |
| Shallow history or a truncated scan | May miss changes | Set `fetch-depth: 0`, check the base ref and split diffs beyond the scan cap. |
| No local test command | Reports `SKIP` | Run your suite separately or set `check-command` after installing dependencies on a trusted runner. |
| Test gate says `REVIEW` or `HOLD` | Warns, or fails the job with `test-gate: enforce` | Compare the old and the new line in the summary. Confirm that each removal or new expectation is intended. |
| No new test fails without the change | Shown in the summary | For a bug fix, ask for a test that fails on the old code. |

**Can it verify that an agent ran tests?** A file count or an exit code cannot establish that. [Turn on the test gate](#check-that-the-tests-really-ran) to count the tests that ran and to replay the tests of the base. For more, see [the next steps after a warning](https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=docs#github-review). None of these checks proves correctness.

**Can I use it on fork PRs?** Keep the starter read-only. For a sticky comment on trusted PRs, grant `pull-requests: write` and change `comment-on-pr` to `'true'`. Comments call the GitHub API and can expose filenames to PR readers. The starter keeps this off. A guide link is a normal hyperlink. The guard sends no click or install events.

**Does it upload the diff?** The starter makes no AdaptOrch API call. Passing `api-key` requests hosted mode. Attaching a sanitized diff to that request requires explicit `include-git-diff: 'true'`. Review exactly what you send before enabling hosted mode.

Under the hood, the runner executes deterministic stdlib-only checks with zero external calls: **cross-module coupling graph, transitive downstream blast radius, exported-symbol counts & cycle-aware review waves**, **PR size gating (`XS`–`XL`)**, **19 vendor secret rules + context-bound quoted/unquoted/Base64 entropy detection** (covering spaces, Unicode paths, lockfiles, renames, and unclosed PEM keys), **6 stateful YAML CI/workflow supply-chain hazard rules** (`pull_request_target`, `write-all`, broad `permissions: write`, `pull_request_target` head checkout, unpinned mutable refs, script injection), **streaming bounded 4 MiB diff reads**, **0-test & net-test-deletion detection**, **SARIF 2.1.0 output with `partialFingerprints`**, and **verifiable Zero-Source execution receipts**.

## Save a SARIF report or a receipt

Add these inputs under the guard step’s `with` block. Use new workspace-relative paths. The files remain on the runner unless you explicitly publish them.

```yaml
          sarif-file: adaptorch.sarif
          receipt-file: adaptorch-receipt.json
```

SARIF includes finding locations. The receipt includes the base ref, commit SHA, structural counts and digests. Its self-digest can detect changes against a trusted copy. It does not authenticate the issuer.

For [GitHub code scanning](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file), add `id: prguard` on the guard step next to `uses`. Keep `contents: read`, grant `security-events: write` and add `actions: read` in private repositories. Check fork policies and code scanning availability before enabling this optional upload. This step runs only when the guard produced the report.

```yaml
      - name: Upload findings to GitHub code scanning
        if: ${{ !cancelled() && steps.prguard.outputs.sarif-sha256 != '' }}
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4
        with:
          sarif_file: adaptorch.sarif
```

---

## Local PESCO-LITE review topologies

PESCO-LITE classifies every PR deterministically from open structural signals (diff size bucket, changed files, distinct code modules excluding `tests/` and `docs/`, source-vs-test touch counts, CI workflow edits, secret alerts, and optional local check command):

| `pesco-topology` | `pesco-risk` | Triggered when | Recommended CI / Review Action |
| --- | --- | --- | --- |
| `SINGLE_PASS` | `LOW` | `XS`/`S` diff, ≤ 3 files, ≤ 2 code modules, tests touched (or docs-only), `0` test net deletions, `0` CI touches, full diff, `0` alerts | Fast single-pass review |
| `SEQUENTIAL_CHECKLIST` | `MEDIUM` / `HIGH` | `M` diff, > 3 files, CI workflow edit or supply-chain hazard, net test deletions, shallow/truncated diff, circular module dependency, or strongly coupled 3+ module chain (density ≥ 0.50, ≥ 3 waves) | Review dependency waves, cycles, CI hazards, or missing tests sequentially |
| `PARALLEL_MODULE_SPLIT` | `MEDIUM` / `HIGH` | `L` diff or ≥ 3 uncoupled/lightly coupled code modules touched without cycles | Split review across topological waves (`pesco-plan-json.module_graph.waves`) before integration |
| `ESCALATE_GUARD` | `HIGH` / `BLOCKED` | `XL` diff, secret/sensitive-file alert, `max-pr-size` exceeded, `fail-on-zero-tests`, or failed `check-command` | Block or split PR and resolve guard findings before merge |

### Ordered PESCO-LITE checks (`pesco-checks`)

| Order | Check | States | What it checks |
| ---: | --- | --- | --- |
| 1 | `secret-hygiene` | `PASS` / `WARN` / `FAIL` | `.env` (excluding templates), `*.pem`, `*.key`, SSH keys, sensitive renames, 19 vendor credential rules (OpenAI/Anthropic, GitHub, AWS, Google, Slack, Stripe keys & `whsec_`, Groq, HF, npm, PyPI, GitLab, Supabase `sbp_`, DigitalOcean `dop_v1_`, xAI `xai-`, SendGrid `SG.`, DB URIs), and context-bound high-entropy assignments across all files including lockfiles & spaces/Unicode paths |
| 2 | `diff-scope` | `PASS` / `WARN` / `FAIL` | PR size bucket (`XS` ≤ 10, `S` ≤ 100, `M` ≤ 300, `L` ≤ 800, `XL` > 800) + optional `max-pr-size` (`off`/`S`/`M`/`L`/`XL`) |
| 3 | `test-coverage-touch` | `PASS` / `WARN` / `FAIL` / `SKIP` | Flags executable source edits with `0` test files updated or net test-line deletions; docs-only PRs cleanly `SKIP` |
| 4 | `ci-workflow-touch` | `PASS` / `WARN` | Flags `.github/workflows/*.yml`, `action.yml`, and CI pipeline edits plus 6 stateful YAML supply-chain hazards (`workflow-pull-request-target`, `workflow-write-all-permissions`, `workflow-broad-write-permission`, `workflow-pr-target-head-checkout`, `workflow-unpinned-mutable-ref`, `workflow-script-injection`) |
| 5 | `module-blast-radius` | `PASS` / `WARN` | Counts distinct code modules across 100% of changed files, extracts static cross-module imports (Python AST + relative dir imports, JS/TS, Go, Rust braced `use`/`mod`), computes transitive downstream impact and exported-symbol counts (integers only), detects circular dependencies via iterative Tarjan SCC, and builds dependency-first topological review waves |
| 6 | `diff-integrity` | `PASS` / `WARN` | Flags shallow clones (`fetch-depth: 1`), streaming raw diffs exceeding the 4 MiB hunk scan cap, or capped secret-alert / CI-hazard lists (> 25) |
| 7 | `local-check-command` | `PASS` / `FAIL` / `SKIP` | Optional `shell=False` command with stripped `AO_*`/`GITHUB_TOKEN` env, background stdout draining, process-group timeout termination, and bounded SHA-256 output hashing |
| 8 | `test-gate` | `PASS` / `WARN` / `FAIL` | Present only when `test-gate` is `report` or `enforce`. Tests that ran, and the tests of the base on the new code. A change it questions is never `LOW` risk |

---

## Security & Zero-BYOK boundary

- **Zero-BYOK (permanently enforced):** Per-request provider inputs (`provider`, `provider-model`, `provider-api-key`) and `X-Provider*` / `X-BYOK*` headers are disabled fail-closed (`byok_removed`). Use keyless local PESCO-LITE mode, pair with your active host LLM via [AdaptOrch MCP](https://github.com/dmae97/Adaptorch-MCP), or use hosted AdaptOrch runs with `api-key` only.
- **`check-command` environment:** Before running `check-command`, AdaptOrch strips `AO_*`, `GITHUB_TOKEN`, `GH_TOKEN`, and Actions runtime tokens from the child environment and executes with `shell=False`. A command can still read the workspace and other environment variables. Run only trusted commands.
- **Fork PRs & `pull_request_target` safety:** On fork PRs triggered by `pull_request`, GitHub normally issues a read-only `GITHUB_TOKEN`; sticky comments gracefully emit a `::notice::` while Job Summary, inline annotations, and SARIF still work. **Never** run `check-command` on untrusted fork `HEAD` under `pull_request_target`.
- **Markdown & HTTP hardening:** Untrusted PR filenames are fence-escaped in Markdown tables; sticky-comment updates verify bot authorship (`user.type == "Bot"` or `[bot]`) so external commenters cannot hijack updates; HTTP clients disable ambient proxies, block 3xx redirects, enforce TLS ≥ 1.2, and bound response sizes. Supports GitHub Enterprise Server via `GITHUB_API_URL`.
- **Public distribution checks** run on every commit by `scripts/check_public_boundary.py` (exact file allowlist, Python stdlib-only import wall, Zero-BYOK check, and anti-reversing guards).
- **Honest verification boundary:** PESCO-LITE checks structural diff hygiene and optional command exit codes (`is_correctness_proof: false`); it does not prove semantic correctness.

---

## Inputs & Outputs

<details>
<summary><strong>All Inputs (click to expand)</strong></summary>

| Input | Default | Description |
| --- | --- | --- |
| `check-command` | — | Optional single local command (`shell=False`, stripped secret env) in keyless mode (e.g. `pytest -q`). |
| `check-timeout-seconds` | `'300'` | Timeout in seconds for `check-command` (`5`–`3600`). |
| `test-gate` | `'off'` | `off`, `report` or `enforce`. Needs `check-command` and no `api-key`. Reads the outcome of each test and replays the tests of the base on the new code. |
| `test-proof` | `'true'` | Runs new and edited tests on the old code and shows how many fail there. One more run when tests changed. |
| `test-report` | — | Workspace-relative path or glob ending in `.xml` that `check-command` writes. Leave empty for the [runners that need no setup](#check-that-the-tests-really-ran). Matching files are deleted before the run, and a file that git tracks is refused. |
| `gate-waiver-label` | `'adaptorch-reviewed'` | Label that lets a `HOLD` or `REVIEW` through in `enforce` mode, in the run that adding it starts. A `FAIL` is never waived. |
| `fail-on-secrets` | `'true'` | Fail when potential secrets or sensitive files appear in the PR diff. |
| `fail-on-zero-tests` | `'false'` | Fail when executable source files change with `0` test files updated. |
| `max-pr-size` | `'off'` | Optional size gate: `off`, `S`, `M`, `L`, or `XL`. |
| `annotations` | `'true'` | Emit inline `::error`/`::warning` annotations for secret alerts, tests of the base that changed, CI touches, and shallow clones. |
| `sarif-file` | — | Optional new workspace-relative path to write a SARIF 2.1.0 report (zero raw secrets). |
| `receipt-file` | — | Optional new workspace-relative path to write a Zero-Source receipt JSON. |
| `diff-base-ref` | auto | Explicit base git ref (defaults to `origin/${GITHUB_BASE_REF}`, event base SHA, or `HEAD~1`). |
| `diff-paths` / `diff-exclude` | all / built-in | Comma- or newline-separated relative pathspecs / exclude globs. |
| `diff-max-bytes` | `'12288'` | Max UTF-8 bytes of sanitized diff (`1024`–`524288`). |
| `comment-on-pr` | `'true'` | Post or update one bot-owned sticky PR comment (`<!-- adaptorch-action-report -->`). |
| `github-token` | `${{ github.token }}` | Token used only for the sticky PR comment API call. |
| `api-key` | — | *Optional.* Omit for keyless PESCO-LITE mode; pass only for hosted [adaptorch.com](https://adaptorch.com) runs. |
| `include-git-diff` | `'false'` | *Remote mode only.* Attach sanitized diff to `global_context`. |
| `prompt` / `run-spec-file` / `context-file` / `resume-run-id` | — | *Remote mode only.* Choose one of `prompt`, `run-spec-file`, or `resume-run-id`. |
| `idempotency-key` / `api-url` / `wait-timeout-seconds` / `poll-interval-seconds` / `verification` / `report-file` | defaults | *Remote mode only.* Submission recovery, origin validation, polling, and terminal report download. |
| `provider` / `provider-model` / `provider-api-key` | — | *Deprecated & disabled (`byok_removed`).* Fail closed if supplied. |

</details>

<details>
<summary><strong>All Outputs (click to expand)</strong></summary>

| Output | Description |
| --- | --- |
| `status` | `SUCCEEDED` or `FAILED` (keyless mode) or server status (remote mode) |
| `pesco-mode` | `local-lite` in keyless mode |
| `pesco-topology` | `SINGLE_PASS`, `SEQUENTIAL_CHECKLIST`, `PARALLEL_MODULE_SPLIT`, or `ESCALATE_GUARD` |
| `pesco-risk` | `LOW`, `MEDIUM`, `HIGH`, or `BLOCKED` |
| `pesco-reason` | Concise deterministic rationale (lists all triggered blockers) |
| `pesco-checks` | Ordered check trace (`secret-hygiene`, `diff-scope`, `test-coverage-touch`, `ci-workflow-touch`, `module-blast-radius`, `diff-integrity`, `local-check-command`, and `test-gate` when it is on) |
| `gate-verdict` / `gate-reasons` | `PASS`, `REVIEW`, `HOLD` or `FAIL`, and its reason codes, when `test-gate` is on |
| `tests-executed` / `tests-skipped` | Tests that ran or were skipped on this change, or `unknown` |
| `base-tests-gone` / `base-tests-changed` / `gate-suite-runs` | Tests of the base that no longer run and no longer pass, tests that pass only as rewritten, and how often the command ran |
| `tests-edited` / `tests-failing-before` | New and edited tests, and those of them that fail on the old code, or `unknown` |
| `pesco-plan-json` | Deterministic JSON review stage plan (`adaptorch.pesco-lite-plan/v1`) |
| `sarif-sha256` / `receipt-sha256` | SHA-256 digests of generated SARIF 2.1.0 and Zero-Source receipt files |
| `pr-size` / `additions` / `deletions` | Diff size bucket (`XS`–`XL`) and total line counts |
| `diff-files` / `test-files` / `ci-files` / `ci-hazards` / `binary-files` / `secret-alerts` | Changed file role counts, CI supply-chain hazard count, and total secret/sensitive-file alert count |
| `diff-sha256` / `diff-bytes` / `diff-truncated` | Sanitized diff digest and bounding metadata |
| `check-exit-code` / `pr-comment-action` | Optional `check-command` exit code and sticky comment outcome (`created`, `updated`, `skipped`, `disabled`) |
| `run-id` / `result-status` / `evaluation-status` / `verification-status` / `idempotency-key` / `report-sha256` | *Remote mode only.* Hosted execution and evidence metadata |

</details>

---

## For AI coding agents (machine-readable setup & plan schema)

When asked to add a PR guard without API keys or external data egress, add `.github/workflows/adaptorch-pesco-lite.yml` with `actions/checkout@v4` (`fetch-depth: 0`) and `dmae97/adaptorch-action@v1`. Parse `steps.<id>.outputs.pesco-plan-json` directly:

```json
{
  "schema_version": "adaptorch.pesco-lite-plan/v1",
  "mode": "local-lite",
  "zero_byok": true,
  "is_correctness_proof": false,
  "topology": "SINGLE_PASS | SEQUENTIAL_CHECKLIST | PARALLEL_MODULE_SPLIT | ESCALATE_GUARD",
  "risk": "LOW | MEDIUM | HIGH | BLOCKED",
  "ci_hazards_count": 0,
  "modules_touched": ["src/core", "src/service"],
  "review_stages": [{"stage": 1, "mode": "module_review", "targets": ["src/core"]}],
  "module_graph": {
    "modules": ["src/core", "src/service"],
    "edges": [{"from": "src/service", "to": "src/core"}],
    "waves": [["src/core"], ["src/service"]],
    "cycles": [],
    "coupling_density": 0.5,
    "review_priority": [{"module": "src/core", "risk_score": 25, "fan_in": 1, "downstream_count": 1, "exported_symbols_count": 2, "churn_lines": 12, "untested": false, "in_cycle": false, "reasons": ["fan_in=1", "churn=12"]}]
  },
  "checks": [{"name": "secret-hygiene", "status": "PASS", "detail": "..."}],
  "reason": "..."
}
```

Use `review_stages` in order: review earlier `module_graph.waves` before their importers, and treat any non-empty `module_graph.cycles` as a single coupled review unit. Always keep `is_correctness_proof: false` explicit when summarizing results.

## Comparison: keyless local PR guard vs LLM-based PR bots

| Capability | AdaptOrch PESCO-LITE (`dmae97/adaptorch-action@v1`) | Hosted LLM PR reviewers |
| --- | --- | --- |
| API key or BYOK required | No (0 API key, 0 BYOK) | Usually required |
| Source code leaves the runner | No (100% local stdlib Python) | Usually sent to external APIs |
| Runtime dependencies | Python 3.11+ standard library only | Node/Docker/SDK + remote API |
| Deterministic output & SARIF 2.1.0 | Yes (`partialFingerprints` included) | Non-deterministic prose |
| Static module coupling & cycle waves | Yes (Python AST, JS/TS, Go, Rust) | Prompt-dependent |
| CI supply-chain hazard rules | Yes (6 stateful YAML rules) | Prompt-dependent |
| Semantic bug or correctness proof | No (`is_correctness_proof: false`) | Best-effort review comments |

## Frequently asked questions

**Does `dmae97/adaptorch-action@v1` require an AdaptOrch account or API key?**
No. Omit `api-key` to run keyless local PESCO-LITE mode with zero outbound API calls (only optional sticky PR comments call the GitHub API using `github-token`).

**Does it emit raw secret values or source code into logs, SARIF, or receipts?**
No. Secret findings emit rule name, file path, and line number only. With `test-gate` on, the job summary and the optional comment show up to 12 changed lines of each test in question. Lines that look like credentials are redacted there. SARIF `partialFingerprints` hash only rule ID, URI, line, and subrule or test name. Zero-Source receipts record only canonical SHA-256 digests, counts, and check statuses.

**How does it handle Python, JS/TS, Go, and Rust cross-module dependencies?**
When `actions/checkout` provides local source files, `review_graph.py` extracts imports across changed source modules (AST for Python, import/use patterns for JS/TS, Go, and Rust), detects circular dependencies with iterative Tarjan SCC, and outputs dependency-first review waves. Symlinks pointing outside `GITHUB_WORKSPACE` are ignored.

**Does passing PESCO-LITE prove a pull request is correct?**
No. It checks structural diff hygiene, static coupling, CI workflow patterns, secret rules, and optional local command exit codes (`is_correctness_proof: false`).

---

## Ecosystem & discovery

- **AdaptOrch Platform & Pricing:** [adaptorch.com](https://adaptorch.com) · [pricing.txt](https://adaptorch.com/pricing.txt) · [Demo](https://adaptorch.com/demo/)
- **Companion Repos:** [dmae97/adaptorch-skills](https://github.com/dmae97/adaptorch-skills) (`npx skills add dmae97/adaptorch-skills`) · [dmae97/Adaptorch-MCP](https://github.com/dmae97/Adaptorch-MCP) (MCP Server, CLI & Python SDK) · [dmae97/adaptorch-claude-plugin](https://github.com/dmae97/adaptorch-claude-plugin) (Claude Code Plugin)
- **Guides & Comparisons:** [Verify AI-Generated Code](https://adaptorch.com/verify-ai-generated-code/) · [AI PR Review Tools](https://adaptorch.com/compare/ai-pr-review-tools/) · [llms.txt](https://adaptorch.com/llms.txt) · [Security](https://adaptorch.com/security) · [Support](https://adaptorch.com/support)

## License

Proprietary — Copyright ClassicMate. All rights reserved. See `LICENSE`.
