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

**AdaptOrch PR Guard** is a GitHub Action that flags potential secrets, source edits without test changes, and workflow changes in pull requests. It works on PRs from developers and AI coding agents. The starter workflow reads the diff on your runner and writes to the GitHub Actions job summary. It needs no AdaptOrch account, API key or model provider.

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

**Can it verify that an agent ran tests?** A file count cannot establish that. An optional `check-command` records a process exit code. A zero exit code alone does not show that meaningful tests ran. For a local review of weakened assertions and test execution, see [AdaptOrch CLI and MCP](https://github.com/dmae97/Adaptorch-MCP) or [the next steps after a warning](https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=docs#github-review). None of these checks proves correctness.

**Can I use it on fork PRs?** Keep the starter read-only. For a sticky comment on trusted PRs, grant `pull-requests: write` and change `comment-on-pr` to `'true'`. Comments call the GitHub API and can expose filenames to PR readers. The starter keeps this off. A guide link is a normal hyperlink. The guard sends no click or install events.

**Does it upload the diff?** The starter makes no AdaptOrch API call. Passing `api-key` requests hosted mode. Attaching a sanitized diff to that request requires explicit `include-git-diff: 'true'`. Review exactly what you send before enabling hosted mode.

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
| `SINGLE_PASS` | `LOW` | `XS`/`S` diff, ≤ 3 files, ≤ 2 code modules, tests touched (or docs-only), `0` CI touches, `0` alerts | Fast single-pass review |
| `SEQUENTIAL_CHECKLIST` | `MEDIUM` | `M` diff, > 3 files, CI workflow edit, or source files changed with `0` test files updated | Review code/CI first, then verify test coverage |
| `PARALLEL_MODULE_SPLIT` | `MEDIUM` / `HIGH` | `L` diff or ≥ 3 distinct code modules touched | Split review in parallel by module boundary (`pesco-plan-json`) before integration |
| `ESCALATE_GUARD` | `HIGH` / `BLOCKED` | `XL` diff, secret/sensitive-file alert, `max-pr-size` exceeded, `fail-on-zero-tests`, or failed `check-command` | Block or split PR and resolve guard findings before merge |

### Seven ordered PESCO-LITE structural checks (`pesco-checks`)

| Order | Check | States | What it checks |
| ---: | --- | --- | --- |
| 1 | `secret-hygiene` | `PASS` / `WARN` / `FAIL` | `.env` (excluding `.env.example`/`.sample`/`.template`), `*.pem`, `*.key`, SSH keys, and 14 credential rules (`sk-`, `ghp_`, `AKIA`/`ASIA`, `AIza`, `xox*`, Stripe, Groq, HF, npm, PyPI, GitLab, DB URIs) across all files including lockfiles & spaces/Unicode paths |
| 2 | `diff-scope` | `PASS` / `WARN` / `FAIL` | PR size bucket (`XS` ≤ 10, `S` ≤ 100, `M` ≤ 300, `L` ≤ 800, `XL` > 800) + optional `max-pr-size` (`off`/`S`/`M`/`L`/`XL`) |
| 3 | `test-coverage-touch` | `PASS` / `WARN` / `FAIL` / `SKIP` | Flags executable source edits with `0` test files updated or net test-line deletions; docs-only PRs cleanly `SKIP` |
| 4 | `ci-workflow-touch` | `PASS` / `WARN` | Flags `.github/workflows/*.yml`, `action.yml`, and CI pipeline edits for permission & SHA-pinning review |
| 5 | `module-blast-radius` | `PASS` / `WARN` | Counts distinct code modules across 100% of changed files (beyond 50 files; excludes `tests/` and `docs/`) |
| 6 | `diff-integrity` | `PASS` / `WARN` | Flags shallow clones (`fetch-depth: 1`) or raw diffs exceeding the 4 MiB hunk scan cap |
| 7 | `local-check-command` | `PASS` / `FAIL` / `SKIP` | Optional `shell=False` command with stripped `AO_*`/`GITHUB_TOKEN` env and bounded SHA-256 output hashing |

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
| `fail-on-secrets` | `'true'` | Fail when potential secrets or sensitive files appear in the PR diff. |
| `fail-on-zero-tests` | `'false'` | Fail when executable source files change with `0` test files updated. |
| `max-pr-size` | `'off'` | Optional size gate: `off`, `S`, `M`, `L`, or `XL`. |
| `annotations` | `'true'` | Emit inline `::error`/`::warning` annotations for secret alerts, CI touches, and shallow clones. |
| `sarif-file` | — | Optional new workspace-relative path to write a SARIF 2.1.0 report (zero raw secrets). |
| `receipt-file` | — | Optional new workspace-relative path to write a Zero-Source receipt JSON. |
| `diff-base-ref` | auto | Explicit base git ref (defaults to `origin/${GITHUB_BASE_REF}`, event base SHA, or `HEAD~1`). |
| `diff-paths` / `diff-exclude` | all / built-in | Comma- or newline-separated relative pathspecs / exclude globs. |
| `diff-max-bytes` | `'12288'` | Max UTF-8 bytes of sanitized diff (`1024`–`524288`). |
| `comment-on-pr` | `'true'` | Post or update one bot-owned sticky PR comment (`<!-- adaptorch-action-report -->`). |
| `github-token` | `${{ github.token }}` | Token used only for the sticky PR comment API call. |
| `api-key` | — | *Optional.* Omit for keyless PESCO-LITE mode; pass only for hosted [adaptorch.com](https://adaptorch.com/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme) runs. |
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
| `pesco-checks` | Ordered check trace (`secret-hygiene`, `diff-scope`, `test-coverage-touch`, `ci-workflow-touch`, `module-blast-radius`, `diff-integrity`, `local-check-command`) |
| `pesco-plan-json` | Deterministic JSON review stage plan (`adaptorch.pesco-lite-plan/v1`) |
| `sarif-sha256` / `receipt-sha256` | SHA-256 digests of generated SARIF 2.1.0 and Zero-Source receipt files |
| `pr-size` / `additions` / `deletions` | Diff size bucket (`XS`–`XL`) and total line counts |
| `diff-files` / `test-files` / `ci-files` / `binary-files` / `secret-alerts` | Changed file role counts and total secret/sensitive-file alert count |
| `diff-sha256` / `diff-bytes` / `diff-truncated` | Sanitized diff digest and bounding metadata |
| `check-exit-code` / `pr-comment-action` | Optional `check-command` exit code and sticky comment outcome (`created`, `updated`, `skipped`, `disabled`) |
| `run-id` / `result-status` / `evaluation-status` / `verification-status` / `idempotency-key` / `report-sha256` | *Remote mode only.* Hosted execution and evidence metadata |

</details>

---

## Ecosystem & discovery

- **AdaptOrch Platform & Pricing:** [adaptorch.com](https://adaptorch.com/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme) · [pricing.txt](https://adaptorch.com/pricing.txt) · [Demo](https://adaptorch.com/demo/)
- **Companion Repos:** [dmae97/Adaptorch-MCP](https://github.com/dmae97/Adaptorch-MCP) (MCP Server, CLI & Python SDK) · [dmae97/adaptorch-claude-plugin](https://github.com/dmae97/adaptorch-claude-plugin) (Claude Code Plugin)
- **Guides & Comparisons:** [Verify AI-Generated Code](https://adaptorch.com/verify-ai-generated-code/) · [AI PR Review Tools](https://adaptorch.com/compare/ai-pr-review-tools/) · [llms.txt](https://adaptorch.com/llms.txt) · [Security](https://adaptorch.com/security) · [Support](https://adaptorch.com/support)

## License

Proprietary — Copyright ClassicMate. All rights reserved. See `LICENSE`.
