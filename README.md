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
  <a href="https://github.com/marketplace/actions/adaptorch-pesco-lite-pr-guard"><img alt="GitHub Marketplace v1.1.0" src="https://img.shields.io/badge/GitHub_Marketplace-v1.1.0-141414?style=flat-square&logo=github"></a>
  <img alt="Zero API Key PESCO-LITE" src="https://img.shields.io/badge/PESCO--LITE-Zero%20API%20Key-0f766e?style=flat-square">
  <img alt="Python 3.11 and 3.12" src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?style=flat-square&logo=python&logoColor=white">
  <a href="https://github.com/dmae97/Adaptorch-MCP/pull/32"><img alt="Live Demo PR" src="https://img.shields.io/badge/Live_Demo_PR-Adaptorch--MCP%20%2332-b8261f?style=flat-square"></a>
  <a href="https://adaptorch.com"><img alt="Live on adaptorch.com" src="https://img.shields.io/badge/live-adaptorch.com-00d26a?style=flat-square"></a>
  <a href="https://arxiv.org/abs/2602.16873"><img alt="arXiv 2602.16873" src="https://img.shields.io/badge/arXiv-2602.16873-b31b1b?style=flat-square&logo=arxiv&logoColor=white"></a>
  <img alt="License Proprietary" src="https://img.shields.io/badge/license-Proprietary-94a3b8?style=flat-square">
</p>

**AdaptOrch PESCO-LITE PR Guard** (`dmae97/adaptorch-action@v1`) is the **zero-API-key, 100% local-runner GitHub Action** for [AdaptOrch](https://adaptorch.com) — bringing **deterministic PESCO-LITE review topology advice**, **PR diff blast-radius & size gating (`XS`–`XL`)**, **0-test source-edit alerts**, **secret/sensitive-file blocking**, and **one self-updating sticky PR comment** directly into CI for **Claude Code, Cursor, GitHub Copilot, and Codex** pull requests.

Nothing leaves your GitHub runner in PESCO-LITE mode. No signup, no API key, no credit card, and zero proprietary engine binaries shipped in this repository.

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

## Local PESCO-LITE vs Hosted AdaptOrch

| Capability | Local PESCO-LITE (`dmae97/adaptorch-action@v1`) | Hosted AdaptOrch ([adaptorch.com](https://adaptorch.com)) |
| --- | --- | --- |
| API key / signup required | **None (Zero API key)** | Free tier: **30 Zero-Source receipts/mo** (no card) · Plus $19 · Pro $39 · Team $79 |
| Runs 100% inside GitHub runner | **Yes** (source never leaves runner) | Hosted engine + optional Zero-Source CLI (`adaptorch audit`) |
| PESCO structural topology & risk advice | **Local PESCO-LITE** (open structural heuristics) | **Hosted PESCO routing engine** (DAG validation, policy & cost advice) |
| PR size, blast radius, 0-test & secret guard | **Included** | Included + deep test-tampering checks (`assert True`, `it.skip`, deleted assertions) |
| Multi-model synthesis & verifiable receipts | — | Included (`adaptorch-mcp`, CLI, Python SDK, or optional `api-key` escalation) |

> Need hosted AdaptOrch verification or MCP integration inside Claude Code / Cursor / Codex? See **[dmae97/Adaptorch-MCP](https://github.com/dmae97/Adaptorch-MCP)** or pass an optional `api-key` + `include-git-diff: 'true'` to escalate this Action to [adaptorch.com](https://adaptorch.com/app/api-keys).

---

## Architecture & security boundary

- **Zero proprietary engine logic in this repository**: ships only open structural PR heuristics (`github_action/pesco_lite.py`), standard `git diff` plumbing + credential redaction (`github_action/git_diff.py`), sticky PR comment formatting (`github_action/pr_comment.py`), and stdlib HTTP transport (`packages/adaptorch-client`). All private AdaptOrch routing and verification algorithms remain exclusively on the hosted service. Enforced on every CI run by `scripts/check_public_boundary.py`.
- **Hardened execution**: executes `git` and optional `check-command` strictly with `shell=False`, `--no-ext-diff`, `--no-textconv`, ref/path validation, and `--` pathspec separation.
- **Secret protection**: emits inline PR annotations (`::error`) without ever printing secret values, excludes `.env*`, `*.pem`, `*.key`, SSH keys, and lockfiles, and redacts matched tokens.

---

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `check-command` | — | Optional single local command (`shell=False`) to run in keyless PESCO-LITE mode (e.g. `pytest -q`, `npm test`). |
| `fail-on-secrets` | `'true'` | Fail the workflow when potential secrets or sensitive files appear in the PR diff. |
| `max-pr-size` | `'off'` | Optional local PESCO-LITE size cap (`off`, `L`, or `XL`). Fails when PR size meets or exceeds the cap. |
| `diff-base-ref` | auto | Base git ref (`origin/${GITHUB_BASE_REF}`, event base SHA, or `HEAD~1`). |
| `diff-paths` / `diff-exclude` | all / built-in | Comma- or newline-separated relative pathspecs / exclude globs. |
| `diff-max-bytes` | `'12288'` | Max UTF-8 bytes of sanitized diff (`1024`–`524288`). |
| `comment-on-pr` | `'true'` | Create or update one sticky PR comment (`<!-- adaptorch-action-report -->`). |
| `github-token` | `${{ github.token }}` | GitHub token used only for the sticky PR comment API call. |
| `api-key` | — | *Optional.* Omit for keyless PESCO-LITE mode; pass only if escalating to hosted [adaptorch.com](https://adaptorch.com) runs. |

## Outputs

| Output | Description |
| --- | --- |
| `status` | `SUCCEEDED` or `FAILED` |
| `pesco-mode` | `local-lite` in keyless mode |
| `pesco-topology` | `SINGLE_PASS`, `SEQUENTIAL_CHECKLIST`, `PARALLEL_MODULE_SPLIT`, or `ESCALATE_GUARD` |
| `pesco-risk` | `LOW`, `MEDIUM`, `HIGH`, or `BLOCKED` |
| `pesco-reason` | Concise deterministic rationale for the selected review topology |
| `pesco-checks` | Ordered check trace (`secret-hygiene=...`, `diff-scope=...`, `test-coverage-touch=...`, `module-blast-radius=...`, `local-check-command=...`) |
| `pr-size` / `additions` / `deletions` | Diff size bucket (`XS`–`XL`) and total line counts |
| `diff-files` / `test-files` / `secret-alerts` | Changed files, modified test files, and detected secret/sensitive-file alerts |
| `diff-sha256` / `diff-bytes` / `diff-truncated` | Sanitized diff digest and bounding metadata |
| `check-exit-code` / `pr-comment-action` | Optional `check-command` exit code and sticky comment outcome (`created`, `updated`, `skipped`, `disabled`) |

---

## Frequently asked questions

### Does AdaptOrch PESCO-LITE require an API key or account?
No. By default `dmae97/adaptorch-action@v1` runs 100% locally inside your GitHub Actions runner with **zero API key, zero signup, and zero outbound requests** to AdaptOrch servers.

### Does this repository contain the private AdaptOrch engine?
No. Local PESCO-LITE uses transparent, open structural diff heuristics (size bucket, module blast radius, test-file touch ratio, and credential regexes). The private AdaptOrch routing and verification engine runs exclusively on [adaptorch.com](https://adaptorch.com) and is never bundled here.

### How does PESCO-LITE prevent PR comment spam?
It tags its PR comment with `<!-- adaptorch-action-report -->` and updates that single comment in place on every push to the pull request.

---

## Agent discovery & comparisons

- **Start free (no card)**: 30 Zero-Source local receipts/month via `adaptorch audit` → [adaptorch.com/app/signup](https://adaptorch.com/app/signup)
- **Plans & 14-day free trial**: [adaptorch.com/app/pricing](https://adaptorch.com/app/pricing) · [pricing.txt](https://adaptorch.com/pricing.txt)
- **Companion repos**: [dmae97/Adaptorch-MCP](https://github.com/dmae97/Adaptorch-MCP) (MCP Server, CLI & Python SDK) · [dmae97/adaptorch-claude-plugin](https://github.com/dmae97/adaptorch-claude-plugin) (Claude Code Plugin)
- **Verification guides & demo**: [Verify AI-Generated Code](https://adaptorch.com/verify-ai-generated-code/) · [AI Code Review Before Merge](https://adaptorch.com/ai-code-review-before-merge/) · [Agent Run Record](https://adaptorch.com/agent-run-record/) · [Interactive Demo](https://adaptorch.com/demo/)
- **Tool comparisons**: [AI PR Review Tools](https://adaptorch.com/compare/ai-pr-review-tools/) · [vs Claude Code Review](https://adaptorch.com/compare/adaptorch-vs-claude-code-review/) · [vs CodeRabbit](https://adaptorch.com/compare/adaptorch-vs-coderabbit/) · [vs GitHub Copilot Code Review](https://adaptorch.com/compare/adaptorch-vs-copilot-code-review/)
- **Security, Privacy & Discovery**: [Security](https://adaptorch.com/security) · [Privacy](https://adaptorch.com/privacy) · [Support](https://adaptorch.com/support) · [llms.txt](https://adaptorch.com/llms.txt) · [/.well-known/ai-catalog.json](https://adaptorch.com/.well-known/ai-catalog.json)

## License

Proprietary — Copyright ClassicMate. All rights reserved. See `LICENSE`.
