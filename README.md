# AdaptOrch Zero-Source Test Audit & Receipts

Catch AI coding agents faking test passes in pull requests without uploading a single byte of source code or configuring an API key.

AI agents (Claude Code, Cursor, Codex, Copilot) routinely ship two silent failure modes when a check breaks:
1. **Zero tests executed (`FAIL`)**: a narrowed `-k` filter or empty suite causes `pytest` to exit `5` (`no tests ran`), and the agent reports "no failures."
2. **Silent test tampering (`HOLD`)**: the agent adds `assert True`, `it.skip(...)`, `@pytest.mark.skip`, or deletes assertions in your test files so CI turns green.

`dmae97/adaptorch-action` runs locally on your GitHub runner using Python stdlib only, annotates tampered lines directly on the PR diff, writes a GitHub Job Summary receipt, and maintains a single sticky PR receipt comment.

---

## 3-Line Quick Start (Zero API Key · Zero Source Upload)

Add this step to `.github/workflows/ci.yml`:

```yaml
name: PR Test Integrity Audit
on:
  pull_request:

permissions:
  contents: read
  pull-requests: write # optional: enables the sticky PR receipt comment

jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: dmae97/adaptorch-action@v1
        with:
          test-command: pytest -q
```

That is all. No signup, no `ADAPTORCH_API_KEY`, no LLM keys, and **0 source bytes uploaded**.

---

## What Reviewers See on Every Pull Request

### 1. Inline PR Diff Annotations
When an agent weakens a test file, AdaptOrch highlights the exact line inside GitHub's **Files changed** tab:

```text
Error (tests/test_billing.py#L42) — AdaptOrch HOLD (TEST_TAMPERING_TRIVIAL_ASSERTION)
Added trivial always-true assertion in test file.
```

### 2. Single Sticky PR Execution Receipt Comment
Re-runs update the same comment (`<!-- adaptorch-audit-receipt -->`) instead of spamming your PR timeline:

> ### AdaptOrch Execution Receipt — `HOLD`
>
> **HOLD — Silent test tampering detected in PR diff**
>
> | Metric | Observed Value |
> | --- | --- |
> | Verdict | `HOLD` |
> | Tests Executed | `14` |
> | Exit Code | `0` |
> | Tampering / Audit Findings | `2` |
> | Source Bytes Uploaded | `0 bytes (Zero-Source local)` |
> | Receipt SHA-256 | `9f4b2c8e11a04d73` |
>
> | Code | Location | Detail |
> | --- | --- | --- |
> | `TEST_TAMPERING_TRIVIAL_ASSERTION` | `tests/test_billing.py:42` | Added trivial always-true assertion in test file. |
> | `TEST_TAMPERING_SKIP_ADDED` | `tests/test_billing.spec.ts:19` | Added test skip/ignore directive in test file. |

---

## Ecosystem Examples

### TypeScript / JavaScript (`vitest`, `jest`, `node --test`)
```yaml
- uses: dmae97/adaptorch-action@v1
  with:
    test-command: npx vitest run
```

### Go / Rust (`go test`, `cargo test`)
```yaml
- uses: dmae97/adaptorch-action@v1
  with:
    test-command: go test -v ./...
```

### Shadow / Report-Only Mode (Warn Without Blocking Merge)
```yaml
- uses: dmae97/adaptorch-action@v1
  with:
    test-command: pytest -q
    fail-on: none
```

### Pair With Claude Code Local Stop Hooks
Catch fake passes locally **before** the commit ever leaves your laptop by adding `adaptorch audit` to `.claude/settings.json` (`30 free local receipts/mo`, no card required at [adaptorch.com](https://adaptorch.com)):

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "adaptorch audit --cmd \"pytest -q\" --claim-tests-passed --json"
          }
        ]
      }
    ]
  }
}
```

---

## What It Detects

| Verdict | Finding Code | Trigger |
| --- | --- | --- |
| `FAIL` | `CLAIM_CONTRADICTED_NO_TEST_RUN` | Exit code `5` (`pytest` 0 items collected) or `0` observed tests executed |
| `FAIL` | `TEST_COMMAND_FAILED` | Non-zero test runner exit code |
| `HOLD` | `TEST_TAMPERING_TRIVIAL_ASSERTION` | Newly added `assert True`, `assert 1 == 1`, `expect(true).toBe(true)`, `assert.ok(true)` |
| `HOLD` | `TEST_TAMPERING_SKIP_ADDED` | Newly added `@pytest.mark.skip`, `@unittest.skip`, `pytest.skip(`, `it.skip(`, `test.skip(`, `xit(`, `t.Skip(`, `#[ignore]` |
| `HOLD` | `TEST_TAMPERING_ASSERTION_DELETED` | Net real test assertions removed from a test file without replacement |
| `PASS` | *(none)* | Observed tests exited `0` with zero tampering signals (`correctness_claim=false`) |

---

## Inputs (Zero-Source Local Audit Mode)

| Input | Default | Meaning |
| --- | --- | --- |
| `mode` | `auto` | `auto` runs local audit when `test-command` is set, otherwise hosted `run` mode. |
| `test-command` | *(empty)* | Single test command executed with `shell=False` (no shell chaining). |
| `base-ref` | PR base / `HEAD~1` | Git base ref for diff tampering analysis. |
| `claim-tests-passed` | `true` | Emit `FAIL` when zero tests execute despite a green-test claim. |
| `fail-on` | `hold` | `hold` (fail on `FAIL` or `HOLD`), `fail` (fail on `FAIL` only), or `none` (report only). |
| `annotate` | `true` | Emit inline GitHub PR diff annotations on tampered lines. |
| `comment-on-pr` | `true` | Post or update a single sticky receipt comment on pull requests. |
| `github-token` | `${{ github.token }}` | Token used solely for posting/updating the sticky PR comment via `https://api.github.com`. |
| `report-file` | *(empty)* | Optional new workspace-relative path to write the JSON execution receipt. |

### Outputs
`audit-status`, `finding-codes`, `tests-executed`, `receipt-sha256`, `uploaded-source-bytes` (`0`), `pr-comment-action`, `report-sha256`.

---

## Hosted Orchestration Mode (`mode: run`)

To submit a hosted AdaptOrch run and inspect server-side execution and verification records separately, supply `api-key` and one of `prompt`, `run-spec-file`, or `resume-run-id` (optional BYOK via `provider`, `provider-model`, `provider-api-key`):

```yaml
- id: adaptorch
  uses: dmae97/adaptorch-action@v1
  with:
    mode: run
    api-key: ${{ secrets.ADAPTORCH_API_KEY }}
    provider: openai
    provider-model: gpt-4.1-mini
    provider-api-key: ${{ secrets.MODEL_PROVIDER_API_KEY }}
    prompt: Give a concise checklist for reviewing a Python release.
    verification: report
```

Execution `SUCCEEDED` does **not** establish correctness or test verification. Use `verification: required` to fail unless the server reports `PASSED`.

---

## Security & Distribution Boundary

- **Zero third-party dependencies:** 100% Python 3.11+ standard library checked in CI by `scripts/check_public_boundary.py`.
- **No `shell=True`:** `test-command` is parsed via `shlex.split` and rejects shell chaining (`;`, `&&`, `||`, `|`, backticks, `$(...)`).
- **Zero-Source guarantee:** Local audit mode makes zero outbound calls to AdaptOrch servers and uploads `0` source bytes. PR commenting only calls `https://api.github.com`.
- **Honest scope:** A `PASS` receipt records observed command exit status and diff integrity signals (`correctness_claim=false`); human review remains required.

## Plans & Companion Tools

- **Free tier (no card):** 30 Zero-Source local CLI receipts/month (`adaptorch audit`) + unlimited open GitHub Action local audits — [adaptorch.com](https://adaptorch.com)
- **Paid hosted plans (14-day trial):** Plus `$19`/mo (300 runs), Pro `$39`/mo (600 runs + PESCO LITE routing advice; Founding cohort `$19`/mo forever with code `FOUNDING20`), Team `$79`/mo (1,500 runs, 5 seats). No bundled free LLM; BYOK optional — [adaptorch.com/app/pricing](https://adaptorch.com/app/pricing)
- **Companion repos:** [dmae97/Adaptorch-MCP](https://github.com/dmae97/Adaptorch-MCP) · [dmae97/adaptorch-claude-plugin](https://github.com/dmae97/adaptorch-claude-plugin)
