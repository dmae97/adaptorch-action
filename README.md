# AdaptOrch Run, Git Diff & PR Evidence

Run [AdaptOrch](https://adaptorch.com) remote verification on GitHub pull requests—with opt-in sanitized `git diff` collection and one sticky PR report comment.

> **100% Remote-Only Thin Client (Zero Proprietary Logic in Repo)**
> This repository ships only a stdlib-only HTTP client (`packages/adaptorch-client`), safe `git diff` plumbing (`github_action/git_diff.py`), and a sticky PR comment formatter (`github_action/pr_comment.py`). All orchestration, routing, tampering detection, evidence graphs, and verification verdicts execute exclusively on the hosted AdaptOrch service.

## Quick start (PR `git diff` review)

Create an AdaptOrch API key at [adaptorch.com/app/api-keys](https://adaptorch.com/app/api-keys) and add `ADAPTORCH_API_KEY` to your repository secrets.

```yaml
name: AdaptOrch PR Evidence
on:
  pull_request:

permissions:
  contents: read
  pull-requests: write # optional: enables one sticky PR report comment

jobs:
  adaptorch:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: dmae97/adaptorch-action@v1
        with:
          api-key: ${{ secrets.ADAPTORCH_API_KEY }}
          include-git-diff: 'true'
          verification: report
```

### Sticky PR report comment

On `pull_request` events with `pull-requests: write`, the Action creates and updates **one** comment per PR (`<!-- adaptorch-action-report -->`) with only server-reported fields:

```markdown
### AdaptOrch Remote Evidence Report (`SUCCEEDED`)

| Field | Reported Value |
| --- | --- |
| Run ID | `run_01j...` |
| Execution | `SUCCEEDED` |
| Result | `OK` |
| Evaluation | `COMPLETED` |
| Verification | `PASSED` |
| Git Diff Files | `4` |
| Git Diff Bytes | `3842` |
| Git Diff Truncated | `false` |
| Diff SHA-256 | `8a4f9c2e1b7d03f5` |

---
Execution success is not a correctness verdict.
```

## Custom prompt, path filters, and BYOK

Attach a focused `git diff` subset alongside your own task prompt and optional BYOK provider credentials:

```yaml
- uses: dmae97/adaptorch-action@v1
  with:
    api-key: ${{ secrets.ADAPTORCH_API_KEY }}
    provider: openai
    provider-model: gpt-5-mini
    provider-api-key: ${{ secrets.MODEL_PROVIDER_API_KEY }}
    prompt: Review this PR diff for billing and auth regressions.
    include-git-diff: 'true'
    diff-paths: 'src/,tests/'
    diff-exclude: '*.snap,docs/*'
    diff-max-bytes: '12288'
    verification: required
```

## Prompt-only or `run-spec-file` mode (no `git diff`)

`include-git-diff` defaults to `'false'`. Without it, the Action never reads your repository or git history:

```yaml
- uses: dmae97/adaptorch-action@v1
  with:
    api-key: ${{ secrets.ADAPTORCH_API_KEY }}
    prompt: Summarize migration risks for release 2.4.
    context-file: docs/release-notes.md
    verification: report
```

## Inputs

| Input | Required | Default | Description |
| --- | --- | --- | --- |
| `api-key` | Yes | — | AdaptOrch API key from Actions secrets. |
| `include-git-diff` | No | `'false'` | Opt-in sanitized PR/commit `git diff` collection attached to `global_context`. |
| `diff-base-ref` | No | auto | Base git ref (defaults to `origin/${GITHUB_BASE_REF}`, event base SHA, or `HEAD~1`). |
| `diff-paths` | No | all | Comma- or newline-separated workspace-relative pathspecs to include. |
| `diff-exclude` | No | built-in | Extra glob patterns to exclude alongside `.env*`, keys, and lockfiles. |
| `diff-max-bytes` | No | `'12288'` | Max UTF-8 bytes of sanitized diff (`1024`–`524288`; `12288` fits the hosted 16 KiB JSON limit). |
| `prompt` | No | default PR prompt when `include-git-diff: 'true'` | Task prompt; choose one of `prompt`, `run-spec-file`, or `resume-run-id`. |
| `run-spec-file` | No | — | Workspace-relative JSON run specification. |
| `context-file` | No | — | Optional workspace-relative UTF-8 context file sent with `prompt`. |
| `resume-run-id` | No | — | Read-only observation of an existing run ID. |
| `provider` / `provider-model` / `provider-api-key` | No | — | Optional BYOK model credentials (must be supplied together). |
| `verification` | No | `report` | `off`, `report`, or `required` (fails unless server reports `PASSED`). |
| `comment-on-pr` | No | `'true'` | Post or update one sticky PR comment on `pull_request` events. |
| `github-token` | No | `${{ github.token }}` | Used only for the sticky PR comment API call. |
| `api-url` | No | `https://adaptorch.com` | AdaptOrch API origin (HTTPS or loopback HTTP only). |
| `idempotency-key` | No | generated UUID | Recovery UUID for safely retrying uncertain submissions. |
| `wait-timeout-seconds` / `poll-interval-seconds` | No | `180` / `2` | Polling timeout (`1`–`3600`) and interval (`1`–`60`). |
| `report-file` | No | — | Optional new workspace-relative path to save the terminal JSON report. |

## Outputs

`run-id`, `status`, `result-status`, `evaluation-status`, `verification-status`, `idempotency-key`, `report-sha256`, `diff-sha256`, `diff-files`, `diff-bytes`, `diff-truncated`, `pr-comment-action`.

## Data, security, and IP boundary

- **Opt-in diff only**: `git diff` is never collected unless `include-git-diff: 'true'`.
- **Hardened git execution**: runs `git` with `shell=False`, `--no-ext-diff`, `--no-textconv`, strict ref validation, and `--` pathspec separation.
- **Automatic sensitive-file & secret redaction**: excludes `.env*`, `*.pem`, `*.key`, `*credentials*`, `*secret*`, SSH keys, and lockfiles, and replaces credential tokens (`sk-`, `ghp_`, `ado_`, `AKIA`, `PRIVATE KEY`, and passed Action secret inputs) with `[REDACTED]` before upload.
- **No engine code in repo**: enforced on every CI run by `scripts/check_public_boundary.py`.
- **Pricing & policies**: Free ($0/mo, 30 local receipts/mo via CLI), Plus ($19/mo, 300 runs), Pro ($39/mo, 600 runs), Team ($79/mo, 1,500 runs) — see [adaptorch.com/#pricing](https://adaptorch.com/#pricing), [Security](https://adaptorch.com/security), [Privacy](https://adaptorch.com/privacy), and [Support](https://adaptorch.com/support).
