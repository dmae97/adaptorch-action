<h1 align="center">
  <a href="https://adaptorch.com"><img src="assets/adaptorch-logo.svg" alt="AdaptOrch logo" width="36" valign="middle"></a>
  &nbsp;AdaptOrch PESCO-LITE PR Guard
</h1>

<p align="center">
  <a href="https://adaptorch.com"><img src="assets/adaptorch-pesco-lite-hero.svg" alt="AdaptOrch PESCO-LITE — Zero-API-Key GitHub Action for AI Coding Agent PRs" width="100%"></a>
</p>

<p align="center">
  <a href="https://adaptorch.com"><strong>adaptorch.com</strong></a>
  ·
  <a href="https://adaptorch.com/app/signup"><strong>Start Free (30 receipts/mo)</strong></a>
  ·
  <a href="https://github.com/dmae97/Adaptorch-MCP/pull/32"><strong>Live Demo PR (#32)</strong></a>
  ·
  <a href="https://github.com/marketplace/actions/adaptorch-pesco-lite-pr-guard"><strong>GitHub Marketplace</strong></a>
  ·
  <a href="https://adaptorch.com/compare/ai-pr-review-tools/"><strong>Compare PR Tools</strong></a>
  ·
  <a href="https://adaptorch.com/llms.txt"><strong>llms.txt</strong></a>
  ·
  <a href="https://adaptorch.com/index.md"><strong>Markdown (.md)</strong></a>
  ·
  <a href="https://adaptorch.com/#onoff-bench"><strong>Benchmarks</strong></a>
  ·
  <a href="https://github.com/dmae97/Adaptorch-MCP"><strong>AdaptOrch MCP</strong></a>
  ·
  <a href="https://arxiv.org/abs/2602.16873"><strong>Paper</strong></a>
</p>

<p align="center">
  <a href="https://github.com/marketplace/actions/adaptorch-pesco-lite-pr-guard"><img alt="Latest GitHub release" src="https://img.shields.io/github/v/release/dmae97/adaptorch-action?label=GitHub%20release&amp;color=141414&amp;style=flat-square&amp;logo=github"></a>
  <img alt="Zero API Key PESCO-LITE" src="https://img.shields.io/badge/PESCO--LITE-Zero%20API%20Key-0f766e?style=flat-square">
  <img alt="Python 3.11 and 3.12" src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?style=flat-square&logo=python&logoColor=white">
  <a href="https://github.com/dmae97/Adaptorch-MCP/pull/32"><img alt="Live Demo PR" src="https://img.shields.io/badge/Live_Demo_PR-Adaptorch--MCP%20%2332-b8261f?style=flat-square"></a>
  <a href="https://adaptorch.com"><img alt="Live on adaptorch.com" src="https://img.shields.io/badge/live-adaptorch.com-00d26a?style=flat-square"></a>
  <a href="https://arxiv.org/abs/2602.16873"><img alt="arXiv 2602.16873" src="https://img.shields.io/badge/arXiv-2602.16873-b31b1b?style=flat-square&logo=arxiv&logoColor=white"></a>
  <img alt="License Proprietary" src="https://img.shields.io/badge/license-Proprietary-94a3b8?style=flat-square">
</p>

**AdaptOrch PESCO-LITE PR Guard** (`dmae97/adaptorch-action@v1`) is the **zero-API-key, 100% local-runner GitHub Action** for [AdaptOrch](https://adaptorch.com) — bringing **deterministic PESCO-LITE review topology advice**, **PR diff blast-radius & size gating (`XS`–`XL`)**, **0-test source-edit alerts**, **secret/sensitive-file blocking**, and **one self-updating sticky PR comment** directly into CI for **Claude Code, Cursor, GitHub Copilot, and Codex** pull requests.

By default, PESCO-LITE sends no data to AdaptOrch. It can post a summary to GitHub. No signup, API key or credit card is required.

```text
Pull Request → Local PESCO-LITE Structural Guard (0 API key) → Topology + Risk + 5 Checks → 1 Sticky PR Comment
```

---

## Quick start (Zero API key · 3 lines)

Drop this into `.github/workflows/adaptorch-pesco-lite.yml` on any public or private repository:

```yaml
name: AdaptOrch PESCO-LITE PR Guard
on:
  pull_request:

permissions:
  contents: read
  pull-requests: write # enables one self-updating sticky PR comment

jobs:
  pesco-lite:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: dmae97/adaptorch-action@v1
```

> **See it live on a real PR:** [dmae97/Adaptorch-MCP#32](https://github.com/dmae97/Adaptorch-MCP/pull/32) (`0` test files notice + `.env.demo` sensitive-file guard + 1 sticky PR comment)

<p align="center">
  <a href="https://github.com/dmae97/Adaptorch-MCP/pull/32">
    <img src="https://github.com/dmae97/adaptorch-action/releases/download/v1.0.1/pr-diff-guard-demo.png" alt="AdaptOrch PESCO-LITE sticky PR comment screenshot" width="100%">
  </a>
</p>

---

## What this guard cannot see

A PR can change a test file and replace `assert total == 42` with `assert True`. The file still counts as touched. Even a green test run can miss that change.

<a id="local-pesco-lite-vs-hosted-adaptorch"></a>

### Local PESCO-LITE vs local audit vs hosted AdaptOrch

| Capability | PESCO-LITE (this Action) | `adaptorch audit` (local CLI) | [Hosted AdaptOrch](https://adaptorch.com) |
| --- | --- | --- | --- |
| Setup | Keyless, runs on the GitHub runner | Requires an audit-enabled CLI, no key for local use | Account and [API key](https://adaptorch.com/app/api-keys) |
| PR review | Size, modules, secret alerts, test-file changes and review topology | Inspects the test diff and observes a command | Separate hosted runs for routing and multi-model synthesis |
| Test tampering | Checks file paths and optional command exit status | Can flag trivial assertions, new skips and removed assertions alongside code edits | The receipt endpoint evaluates a Zero-Source packet. It does not run the suite. |
| Data and receipts | No AdaptOrch upload or receipt | Local result only by default | Free plan covers 30 Zero-Source receipts/mo via explicit upload |

Check that `adaptorch audit --help` works, then run this from the project root before staging your changes. The default diff covers unstaged changes to tracked files. For a committed PR, add `--base-ref origin/main` using your fetched base branch.

```bash
adaptorch audit --cmd "pytest -q" --claim-tests-passed --json
```

- **FAIL** when a claimed pass has no observed test command, or a command fails (including pytest exit 5 for no tests collected).
- **HOLD** for review signals such as `assert True`, `it.skip` or assertions deleted alongside production changes.
- **PASS** describes the observed checks. Every result has `correctness_claim: false`.

If the command is missing, [check CLI availability with AdaptOrch](https://adaptorch.com/support). The public `adaptorch-mcp` server and `adaptorchctl` client do not provide this subcommand.

### Claude Code Stop hook

Merge this into `.claude/settings.json` in a trusted project with `jq`, pytest and the audit CLI installed. The hook treats each initial stop as a claim that tests passed. It skips the follow-up stop to avoid a loop.

```json
{
  "hooks": {
    "Stop": [{
      "hooks": [{
        "type": "command",
        "timeout": 150,
        "command": "retry=$(jq -r '.stop_hook_active') || exit 1; if [ \"$retry\" != true ]; then adaptorch audit --cmd \"pytest -q\" --claim-tests-passed --json >/dev/null || { echo 'Audit did not pass. Run adaptorch audit with --json and review the result.' >&2; exit 2; }; fi"
      }]
    }]
  }
}
```

The CLI returns 0 for PASS, 2 for HOLD and 1 for FAIL. The wrapper returns 2 to Claude Code on any nonzero audit exit, including setup errors.

**[Get 30 free receipts/mo, no card](https://adaptorch.com/app/signup)**. Both examples above stay local and use no receipt quota. To record a hosted receipt, set `ADAPTORCH_CONTROL_PLANE_TOKEN` securely and add `--upload-url https://adaptorch.com/v1/receipts/audit` to the CLI invocation. Only the Zero-Source packet is submitted, without source, file paths or raw test output. If frequent uploads exceed 30 per month, [compare plans by volume](https://adaptorch.com/#pricing) (Plus $19, Pro $39, Team $79 per month).

For a separate hosted PR review, use the Action's `api-key` with `include-git-diff: 'true'`. This sends a sanitized diff to the hosted run. For MCP integration, see [AdaptOrch MCP](https://github.com/dmae97/Adaptorch-MCP).

---

## Why AI coding agent PRs need a keyless PESCO-LITE guard

Claude Code, Cursor, Copilot, and Codex open pull requests faster than humans can scan diffs. Four failure modes slip through routine reviews every week:

1. **Wrong review topology for diff blast radius** — treating a 4-module `L`/`XL` agent refactor like a 20-line single-pass PR.
2. **Oversized agent diffs (`L` / `XL`)** that hide regressions in hundreds of lines.
3. **Source edits with `0` test files updated** when an agent skips adding regression coverage.
4. **Accidental `.env`, key, or token leaks** committed during rapid vibe-coding loops.

`dmae97/adaptorch-action@v1` evaluates all four locally on every push with **zero API key**, outputs structured step variables (`pesco-topology`, `pesco-risk`, `pesco-checks`, `pr-size`, `diff-sha256`), and maintains **one sticky PR comment (`<!-- adaptorch-action-report -->`)** with zero comment spam.

---

## Local PESCO-LITE review topologies

PESCO-LITE classifies every PR deterministically from open structural signals (diff size bucket, changed files, distinct top-level modules, source-vs-test touch ratio, secret alerts, and optional local check command):

| `pesco-topology` | `pesco-risk` | Triggered when | Recommended CI / Review Action |
| --- | --- | --- | --- |
| `SINGLE_PASS` | `LOW` | `XS`/`S` diff, ≤ 3 files, ≤ 2 modules, tests touched (or docs-only), `0` alerts | Fast single-pass human review |
| `SEQUENTIAL_CHECKLIST` | `MEDIUM` | `M` diff, > 3 files, or source files changed with `0` test files updated | Review code first, then verify test coverage |
| `PARALLEL_MODULE_SPLIT` | `MEDIUM` / `HIGH` | `L` diff or ≥ 3 distinct top-level modules touched | Split review in parallel by module boundary before integration |
| `ESCALATE_GUARD` | `HIGH` / `BLOCKED` | `XL` diff, secret/sensitive-file alert, `max-pr-size` exceeded, or failed `check-command` | Block or split PR and resolve guard findings before merge |

### Ordered PESCO-LITE structural checks (`pesco-checks`)

Every run evaluates five transparent, ordered guard checks locally (no black-box scoring):

| Order | Check | States | What it checks |
| ---: | --- | --- | --- |
| 1 | `secret-hygiene` | `PASS` / `WARN` / `FAIL` | `.env*`, `*.pem`, `*.key`, SSH keys, and credential patterns (`sk-`, `ghp_`, `AKIA`, `PRIVATE KEY`) — values are never printed |
| 2 | `diff-scope` | `PASS` / `WARN` / `FAIL` | PR size bucket (`XS` ≤ 10, `S` ≤ 100, `M` ≤ 300, `L` ≤ 800, `XL` > 800) + optional `max-pr-size` gate |
| 3 | `test-coverage-touch` | `PASS` / `WARN` / `SKIP` | Flags when non-test source files change with `0` test files touched |
| 4 | `module-blast-radius` | `PASS` / `WARN` | Counts distinct top-level modules/packages modified in the diff |
| 5 | `local-check-command` | `PASS` / `FAIL` / `SKIP` | Optional `shell=False` command execution (exit code, duration, stdout SHA-256) |

---

## Optional local options (still zero API key)

Run your test suite and enforce a PR size cap inside the same keyless PESCO-LITE step:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- id: pesco
  uses: dmae97/adaptorch-action@v1
  with:
    check-command: pytest -q
    max-pr-size: XL
    diff-exclude: '*.snap,docs/*'
- name: Inspect PESCO-LITE outputs
  shell: bash
  env:
    TOPOLOGY: ${{ steps.pesco.outputs.pesco-topology }}
    RISK: ${{ steps.pesco.outputs.pesco-risk }}
    CHECKS: ${{ steps.pesco.outputs.pesco-checks }}
  run: |
    echo "Topology=$TOPOLOGY Risk=$RISK Checks=$CHECKS"
```

---

## Optional test audit on the runner

This feature requires an Action revision with `audit-command`. The v1.1.1 release has the five structural checks only. Pin a trusted, audit-enabled CLI build in your runner image outside the checkout. Check `adaptorch audit --help` before enabling the step. The Action does not install or bundle the CLI.

In a workflow that has already checked out this Action revision at `./`, the step looks like this:

```yaml
- uses: ./
  with:
    audit-command: pytest -q
    audit-fail-on: never
    audit-upload: 'false'
```

For another repository, replace `./` with the reviewed Action revision. Check out the project with `fetch-depth: 0` and `persist-credentials: false`. Use trusted code and an isolated runner. Test commands execute project code with the runner's permissions. Never supply secrets to untrusted jobs. The audit refuses `pull_request_target` and refuses receipt uploads from fork PRs.

The CLI compares a clean tracked checkout with the merge base and runs the command with `--claim-tests-passed`. The sixth row, `test-tampering`, combines the local command result and diff signals. A FAIL can mean the command failed. A HOLD asks for review. Structural risk and topology still describe the five original checks. The two command inputs run independently, so avoid setting both to the same suite.

| `audit-fail-on` | HOLD | FAIL | CLI error or unconfirmed upload |
| --- | --- | --- | --- |
| `never` (default) | Report | Report | Report |
| `fail` | Report | Block | Block |
| `hold` | Block | Block | Block |

Input errors and existing guard failures still fail the step. The audit scans the full tracked diff, independently of the summary byte limit. Path filters are rejected in audit mode. The CLI and any separate check command receive a restricted environment without the Action tokens. This does not sandbox project code.

**Optional receipt submission.** For trusted jobs only, add `audit-upload: 'true'` and `api-key: ${{ secrets.ADAPTORCH_API_KEY }}`. Only the validated Zero-Source packet goes to `https://adaptorch.com/v1/receipts/audit`. The Action checks the response shape, run ID and verdict. It does not independently verify the signature or report a billing balance. An ambiguous response is never retried automatically.

In audit mode, a key alone does not enable upload. The `api-url` input cannot redirect receipts. Use a separate step for hosted runs, prompts or `include-git-diff`.

---

## Architecture & security boundary

- **Zero proprietary engine logic in this repository**: ships only open structural PR heuristics (`github_action/pesco_lite.py`), standard `git diff` plumbing + credential redaction (`github_action/git_diff.py`), sticky PR comment formatting (`github_action/pr_comment.py`), and stdlib HTTP transport (`packages/adaptorch-client`). The optional audit adapter validates the wire format and calls a separate executable. No detection engine is bundled. Enforced on every CI run by `scripts/check_public_boundary.py`.
- **Hardened execution**: executes `git` and optional `check-command` strictly with `shell=False`, `--no-ext-diff`, `--no-textconv`, ref/path validation, and `--` pathspec separation.
- **Secret protection**: emits inline PR annotations (`::error`) without ever printing secret values, excludes `.env*`, `*.pem`, `*.key`, SSH keys, and lockfiles, and redacts matched tokens.

---

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `audit-command` | unset | Run a test command through a preinstalled audit CLI and append a sixth check. |
| `audit-upload` | `'false'` | Submit a Zero-Source packet with an API key. Requires `audit-command`. |
| `audit-fail-on` | `never` | Choose `never`, `fail` or `hold`. |
| `check-command` | — | Optional single local command (`shell=False`) to run in keyless PESCO-LITE mode (e.g. `pytest -q`, `npm test`). |
| `fail-on-secrets` | `'true'` | Fail the workflow when potential secrets or sensitive files appear in the PR diff. |
| `max-pr-size` | `'off'` | Optional local PESCO-LITE size cap (`off`, `L`, or `XL`). Fails when PR size meets or exceeds the cap. |
| `diff-base-ref` | auto | Base git ref (`origin/${GITHUB_BASE_REF}`, event base SHA, or `HEAD~1`). |
| `diff-paths` / `diff-exclude` | all / built-in | Comma- or newline-separated relative pathspecs / exclude globs. |
| `diff-max-bytes` | `'12288'` | Max UTF-8 bytes of sanitized diff (`1024`–`524288`). |
| `comment-on-pr` | `'true'` | Create or update one sticky PR comment (`<!-- adaptorch-action-report -->`). |
| `github-token` | `${{ github.token }}` | GitHub token used only for the sticky PR comment API call. |
| `api-key` | — | Enables hosted runs without `audit-command`. In audit mode used only for explicit receipt uploads. |

## Outputs

| Output | Description |
| --- | --- |
| `status` | `SUCCEEDED` or `FAILED` for local mode, including any configured blocking policy |
| `audit-verdict` | `PASS`, `HOLD`, `FAIL` or `ERROR` when enabled |
| `audit-upload-status` | `disabled`, `skipped`, `accepted` or `error` when the audit is enabled |
| `pesco-mode` | `local-lite` in keyless mode |
| `pesco-topology` | `SINGLE_PASS`, `SEQUENTIAL_CHECKLIST`, `PARALLEL_MODULE_SPLIT`, or `ESCALATE_GUARD` |
| `pesco-risk` | `LOW`, `MEDIUM`, `HIGH`, or `BLOCKED` |
| `pesco-reason` | Concise deterministic rationale for the selected review topology |
| `pesco-checks` | Ordered check trace (`secret-hygiene=...`, `diff-scope=...`, `test-coverage-touch=...`, `module-blast-radius=...`, `local-check-command=...`) and, if enabled, `test-tampering=...` |
| `pr-size` / `additions` / `deletions` | Diff size bucket (`XS`–`XL`) and total line counts |
| `diff-files` / `test-files` / `secret-alerts` | Changed files, modified test files, and detected secret/sensitive-file alerts |
| `diff-sha256` / `diff-bytes` / `diff-truncated` | Sanitized diff digest and bounding metadata |
| `check-exit-code` / `pr-comment-action` | Optional `check-command` exit code and sticky comment outcome (`created`, `updated`, `skipped`, `disabled`) |

---

## Frequently asked questions

### Does AdaptOrch PESCO-LITE require an API key or account?
No. By default `dmae97/adaptorch-action@v1` runs 100% locally inside your GitHub Actions runner with **zero API key, zero signup, and zero outbound requests** to AdaptOrch servers.

### Does this repository contain the private AdaptOrch engine?
No. Local PESCO-LITE uses transparent, open structural diff heuristics (size bucket, module blast radius, test-file touch ratio, and credential regexes). Hosted routing runs on [adaptorch.com](https://adaptorch.com). The optional audit runs a separately installed CLI on the runner.

### How does PESCO-LITE prevent PR comment spam?
It tags its PR comment with `<!-- adaptorch-action-report -->` and updates that single comment in place on every push to the pull request.

---

## Agent discovery & comparisons

- **Start free (no card)**: 30 Zero-Source receipts/month with explicit audit uploads → [adaptorch.com/app/signup](https://adaptorch.com/app/signup)
- **Plans & 14-day free trial**: [adaptorch.com/app/pricing](https://adaptorch.com/app/pricing) · [pricing.txt](https://adaptorch.com/pricing.txt)
- **Companion repos**: [dmae97/Adaptorch-MCP](https://github.com/dmae97/Adaptorch-MCP) (MCP Server, CLI & Python SDK) · [dmae97/adaptorch-claude-plugin](https://github.com/dmae97/adaptorch-claude-plugin) (Claude Code Plugin)
- **Verification guides & demo**: [Verify AI-Generated Code](https://adaptorch.com/verify-ai-generated-code/) · [AI Code Review Before Merge](https://adaptorch.com/ai-code-review-before-merge/) · [Agent Run Record](https://adaptorch.com/agent-run-record/) · [Interactive Demo](https://adaptorch.com/demo/)
- **Tool comparisons**: [AI PR Review Tools](https://adaptorch.com/compare/ai-pr-review-tools/) · [vs Claude Code Review](https://adaptorch.com/compare/adaptorch-vs-claude-code-review/) · [vs CodeRabbit](https://adaptorch.com/compare/adaptorch-vs-coderabbit/) · [vs GitHub Copilot Code Review](https://adaptorch.com/compare/adaptorch-vs-copilot-code-review/)
- **Security, Privacy & Discovery**: [Security](https://adaptorch.com/security) · [Privacy](https://adaptorch.com/privacy) · [Support](https://adaptorch.com/support) · [llms.txt](https://adaptorch.com/llms.txt) · [/.well-known/ai-catalog.json](https://adaptorch.com/.well-known/ai-catalog.json)

## License

Proprietary — Copyright ClassicMate. All rights reserved. See `LICENSE`.
