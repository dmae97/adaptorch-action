# AdaptOrch PR Diff Guard & Evidence

**AI Coding Agent PR Hygiene Guard for Claude Code, Cursor, Copilot, and Codex**—catch oversized PR diffs, source edits with `0` test files updated, and accidentally leaked secrets in **3 lines with zero API key and zero signup**.

[![Live Demo PR](https://img.shields.io/badge/Live_Demo_PR-Adaptorch--MCP%20%2332-b3261e?style=flat-square)](https://github.com/dmae97/Adaptorch-MCP/pull/32)
[![GitHub Marketplace](https://img.shields.io/badge/GitHub_Marketplace-v1.0.1-141414?style=flat-square&logo=github)](https://github.com/marketplace/actions/adaptorch-pr-diff-guard-evidence)

> **See it live on a real PR:** [dmae97/Adaptorch-MCP#32](https://github.com/dmae97/Adaptorch-MCP/pull/32) (`0` test files notice + `.env.demo` sensitive-file guard + 1 sticky PR comment)

![AdaptOrch PR Diff Guard live sticky PR comment screenshot](https://github.com/dmae97/adaptorch-action/releases/download/v1.0.1/pr-diff-guard-demo.png)

## Why AI coding agent PRs need a 3-line guard

Claude Code, Cursor, Copilot, and Codex open pull requests faster than humans can scan diffs. Three failure modes slip through routine reviews every week:

1. **Oversized agent diffs (`L` / `XL`)** that hide regressions in hundreds of lines.
2. **Source edits with `0` test files updated** when an agent skips adding regression coverage.
3. **Accidental `.env`, key, or token leaks** committed during rapid vibe-coding loops.

`dmae97/adaptorch-action@v1` catches all three locally inside your GitHub runner with **no API key**, posts **one self-updating sticky PR comment** (zero comment spam), and optionally upgrades to hosted AdaptOrch verification when you pass `api-key`.

## Quick start (No API key required — 3 lines)

Works immediately on any public or private repository. Nothing leaves your GitHub runner in free PR Diff Guard mode.

```yaml
name: AI Agent PR Diff Guard
on:
  pull_request:

permissions:
  contents: read
  pull-requests: write # enables one sticky PR report comment

jobs:
  diff-guard:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: dmae97/adaptorch-action@v1
```

### What you get on every PR (free, zero API key)

- **PR Size Badge (`XS` / `S` / `M` / `L` / `XL`)** + `+additions / -deletions` + collapsible top 10 changed files table.
- **0-Test Edit Alert**: immediately flags when source files change with `0` test files touched.
- **Secret & Sensitive-File Guard**: emits inline PR diff annotations (`::error`) and blocks merge by default (`fail-on-secrets: 'true'`) when `.env*`, `*.pem`, `*.key`, SSH keys, or credential tokens (`sk-`, `ghp_`, `AKIA`, `PRIVATE KEY`) appear in the diff—without ever printing secret values.
- **One Sticky PR Comment (`<!-- adaptorch-action-report -->`)**: updates the exact same comment on every push, keeping PR timelines clean.
- **Optional Local `check-command`**: pass `check-command: pytest -q` (or `npm test`, `go test ./...`, `cargo test`) to record exit code, duration, and output SHA-256 in the same sticky PR comment.

## Optional: run a local check command (still no API key)

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: dmae97/adaptorch-action@v1
  with:
    check-command: pytest -q
    diff-exclude: '*.snap,docs/*'
```

## Optional: hosted AdaptOrch verification (`api-key`)

Need deep AI-agent test-tampering checks (`assert True`, `it.skip`, deleted assertions, 0-test runs) and hosted evidence reports? Create an API key at [adaptorch.com/app/api-keys](https://adaptorch.com/app/api-keys) (Free tier includes **30 receipts/mo, no card required**) and pass `api-key` + `include-git-diff: 'true'`:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: dmae97/adaptorch-action@v1
  with:
    api-key: ${{ secrets.ADAPTORCH_API_KEY }}
    include-git-diff: 'true'
    verification: report
```

## Architecture & security boundary

- **Zero proprietary engine logic in this repository**: ships only stdlib HTTP transport (`packages/adaptorch-client`), standard `git diff` plumbing + open-source credential redaction (`github_action/git_diff.py`), and a sticky PR Markdown formatter (`github_action/pr_comment.py`). All AdaptOrch verification algorithms execute exclusively on the hosted AdaptOrch service. Enforced on every CI run by `scripts/check_public_boundary.py`.
- **Hardened execution**: runs `git` and `check-command` with `shell=False`, `--no-ext-diff`, `--no-textconv`, strict ref/path validation, and `--` pathspec separation.
- **Sensitive-file & secret protection**: excludes `.env*`, `*.pem`, `*.key`, SSH keys, and lockfiles from remote diff uploads, and replaces credential tokens with `[REDACTED]` before transmission.

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `api-key` | — | Optional. Omit for free AI Agent PR Diff Guard; set for hosted AdaptOrch runs. |
| `check-command` | — | Optional single command (`shell=False`) to run in free PR Diff Guard mode. |
| `fail-on-secrets` | `'true'` | Fail when secrets or sensitive files are detected in the PR diff. |
| `include-git-diff` | `'false'` | In remote `api-key` mode, attach redacted `git diff` to `global_context`. |
| `diff-base-ref` | auto | Base git ref (`origin/${GITHUB_BASE_REF}`, event base SHA, or `HEAD~1`). |
| `diff-paths` / `diff-exclude` | all / built-in | Comma- or newline-separated relative pathspecs / exclude globs. |
| `diff-max-bytes` | `'12288'` | Max UTF-8 bytes of sanitized diff (`1024`–`524288`). |
| `comment-on-pr` | `'true'` | Create or update one sticky PR comment on `pull_request` events. |
| `github-token` | `${{ github.token }}` | Token for sticky PR comment API call only. |
| `prompt` / `run-spec-file` / `context-file` / `resume-run-id` | — | Remote mode run inputs (requires `api-key`). |
| `provider` / `provider-model` / `provider-api-key` | — | Optional BYOK credentials (remote mode). |
| `verification` | `report` | `off`, `report`, or `required` (remote mode). |

## Outputs

`status`, `pr-size`, `additions`, `deletions`, `test-files`, `secret-alerts`, `check-exit-code`, `diff-sha256`, `diff-files`, `diff-bytes`, `diff-truncated`, `pr-comment-action`, `run-id`, `result-status`, `evaluation-status`, `verification-status`, `idempotency-key`, `report-sha256`.

## Links

- Live Demo PR: [dmae97/Adaptorch-MCP#32](https://github.com/dmae97/Adaptorch-MCP/pull/32)
- Website & Free Tier (30 receipts/mo): [adaptorch.com](https://adaptorch.com) · [Pricing](https://adaptorch.com/app/pricing)
- Docs & MCP Setup: [adaptorch.com/mcp-docs](https://adaptorch.com/mcp-docs)
- Guides & Verification: [Verify AI-Generated Code](https://adaptorch.com/verify-ai-generated-code/) · [AI Code Review Before Merge](https://adaptorch.com/ai-code-review-before-merge/) · [Agent Run Record](https://adaptorch.com/agent-run-record/) · [Interactive Demo](https://adaptorch.com/demo/)
- Tool Comparisons: [AI PR Review Tools](https://adaptorch.com/compare/ai-pr-review-tools/) · [vs Claude Code Review](https://adaptorch.com/compare/adaptorch-vs-claude-code-review/) · [vs CodeRabbit](https://adaptorch.com/compare/adaptorch-vs-coderabbit/) · [vs Copilot](https://adaptorch.com/compare/adaptorch-vs-copilot-code-review/)
- Security, Privacy & Support: [Security](https://adaptorch.com/security) · [Privacy](https://adaptorch.com/privacy) · [Support](https://adaptorch.com/support)
