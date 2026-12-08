# AdaptOrch PR Diff Guard & Evidence

Drop-in GitHub Action for **instant PR `git diff` size summaries, accidental secret-leak protection, and one sticky PR report comment**—with **zero API key and zero signup required**. Optionally add an AdaptOrch API key to run full remote server-side verification on PR diffs.

## Quick start (No API key required — 3 lines)

Works immediately on any public or private repository. Nothing leaves your GitHub runner in free PR Diff Guard mode.

```yaml
name: PR Diff Guard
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

### What it posts on every PR (1 sticky comment, zero spam)

The Action creates and updates **one** comment per pull request (`<!-- adaptorch-action-report -->`) plus a GitHub Step Summary:

```markdown
### AdaptOrch PR Diff Guard (`OK` · Size `S`)

| Metric | Value |
| --- | --- |
| PR Size | `S` (`+64` / `-12`) |
| Files Changed | `3` (`2` source, `1` test) |
| Secret / Sensitive Alerts | `0` |
| Base Ref -> Head | `origin/main` -> `9936cd9a1b2c` |
| Diff SHA-256 | `4db798b62584fb54` |
```

- **PR Size Bucket (`XS` / `S` / `M` / `L` / `XL`)** + top 10 changed files breakdown.
- **Secret & Sensitive-File Guard**: emits inline PR diff annotations (`::error`) and blocks merge by default (`fail-on-secrets: 'true'`) if `.env*`, `*.pem`, `*.key`, SSH keys, or leaked credentials (`sk-`, `ghp_`, `AKIA`, `PRIVATE KEY`) appear in the diff—without printing secret values.
- **Test-Touch Visibility**: flags when source files change with `0` test files updated.
- **Optional Check Command**: pass `check-command: pytest -q` (or `npm test`, `go test ./...`, `cargo test`) to record exit code, duration, and output SHA-256 in the same sticky PR comment.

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

## Optional: hosted AdaptOrch remote verification (`api-key`)

Need deep AI-agent test-tampering checks, routing, and hosted evidence reports? Create an API key at [adaptorch.com/app/api-keys](https://adaptorch.com/app/api-keys) (Free tier includes 30 receipts/mo, no card required) and pass `api-key` + `include-git-diff: 'true'`:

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

- **Zero proprietary engine logic in this repository**: ships only stdlib HTTP transport (`packages/adaptorch-client`), standard `git diff` plumbing + open-source credential redaction (`github_action/git_diff.py`), and a sticky PR Markdown formatter (`github_action/pr_comment.py`). All AdaptOrch algorithms and verification verdicts execute exclusively on the hosted AdaptOrch service. Enforced on every CI run by `scripts/check_public_boundary.py`.
- **Hardened execution**: runs `git` and `check-command` with `shell=False`, `--no-ext-diff`, `--no-textconv`, strict ref/path validation, and `--` pathspec separation.
- **Sensitive-file & secret protection**: excludes `.env*`, `*.pem`, `*.key`, SSH keys, and lockfiles from remote diff uploads, and replaces credential tokens with `[REDACTED]` before transmission.

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `api-key` | — | Optional. Omit for free PR Diff Guard mode; set for hosted AdaptOrch runs. |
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

- Website & Free Tier (30 receipts/mo): [adaptorch.com](https://adaptorch.com)
- Docs & MCP Setup: [adaptorch.com/mcp-docs](https://adaptorch.com/mcp-docs)
- Security, Privacy & Support: [Security](https://adaptorch.com/security) · [Privacy](https://adaptorch.com/privacy) · [Support](https://adaptorch.com/support)
