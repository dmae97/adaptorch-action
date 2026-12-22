# AdaptOrch PR Guard

**Your agent's pull request is green. Did it delete the failing test?**

[Add it](#add-it-in-one-file) · [What it misses](#what-it-catches-and-what-it-misses) · [Marketplace](https://github.com/marketplace/actions/adaptorch-pesco-lite-pr-guard) · [Pick the right tool](#pick-the-right-tool) · [Inputs and outputs](#inputs-and-outputs)

![A pull request changes a comparison and removes the test that would have failed. The unit tests report OK. AdaptOrch PR Guard reports WARN because three test lines were removed next to a source change.](assets/pr-guard-example.svg)

AdaptOrch PR Guard is a GitHub Action that reads the pull request diff on your runner and writes a short report to the job summary.

- It **fails** the job on strings shaped like credentials and on files such as `.env` or `*.pem`.
- It **warns** when source changes and no test file does, when test files shrink next to a source change, and when a workflow file is edited.
- It needs no AdaptOrch account, API key or model. It treats pull requests from Claude Code, Codex, Cursor, Copilot and people the same way.

## Add it in one file

Save this as `.github/workflows/adaptorch-pr-guard.yml`:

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

Open a pull request, then **Actions → AdaptOrch PR Guard → Summary**. The job can only read the repository, and it posts nothing to the pull request. The runner needs Git and Python 3.11 or later. The same file is in [`examples/`](examples/adaptorch-pr-guard.yml).

## What the report says

These rows come from running v1.2.0 on the pull request in the picture. The full table has seven checks.

| Guard Check | Status | Detail |
| --- | --- | --- |
| `secret-hygiene` | `PASS` | 0 credential patterns or sensitive files detected |
| `diff-scope` | `PASS` | Bounded PR (XS: +1/-4) |
| `test-coverage-touch` | `WARN` | 1 test file(s) touched but net -3 test line(s) removed alongside 1 source file(s) |
| `ci-workflow-touch` | `PASS` | 0 CI workflow files modified |

A warning leaves the job green. It tells the reviewer where to look first.

## What it catches, and what it misses

| In the diff | Result | What still gets through |
| --- | --- | --- |
| A string shaped like a key from AWS, GitHub, Google, Slack, Stripe, npm, PyPI and others, or a file such as `.env`, `*.pem` or `id_rsa` | Job fails | Formats it has no pattern for. It never checks whether a key is live. |
| Source files changed, no test file changed | Warning | Nothing is said about existing tests that already cover the change. |
| Source files changed, and test files lost more lines than they gained | Warning | An assertion rewritten in place keeps the line count, so it passes. So does a pull request that only deletes tests. |
| A workflow, `action.yml` or another CI file changed | Warning | It does not judge whether the edit is safe. |
| More than 300 changed lines | Warning | |

Any file that is not a test, documentation, CI, generated or binary file counts as source. A pull request that only edits `package.json` will therefore warn too.

The guard matches patterns and counts lines. It does not run your tests, and a clean report does not prove that a change is correct. Keep your test suite as a required check.

## Pick the right tool

| You want | Use |
| --- | --- |
| Secrets anywhere in your Git history | [TruffleHog](https://github.com/trufflesecurity/trufflehog) or [Gitleaks](https://github.com/gitleaks/gitleaks) |
| Security problems inside workflow files | [zizmor](https://github.com/zizmorcore/zizmor) or [actionlint](https://github.com/rhysd/actionlint) |
| Your team's own pull request rules, written as code | [Danger](https://github.com/danger/danger-js) |
| To know which assertions your agent's last test run executed | [adaptorch-verify](https://github.com/dmae97/adaptorch-skills), an Agent Skill for Codex, Cursor and Claude Code |
| A few diff signals from one workflow file, with nothing to sign up for | This Action |

They work side by side. The guard does not replace any of them.

## Make it stricter

Add inputs under the guard step's `with`:

```yaml
          fail-on-zero-tests: 'true'  # source changed and no test file did
          max-pr-size: 'XL'           # more than 800 changed lines
```

The deleted-test warning has no strict mode yet.

## Questions

**Does my diff leave the runner?** Not with the workflow above. It makes no AdaptOrch API call. Hosted mode starts only if you pass `api-key`, and even then the diff is attached only with `include-git-diff: 'true'`.

**Can it verify that an agent ran the tests?** No. A file count cannot show that. The optional `check-command` input runs one command and records its exit code. An exit code of 0 does not show which assertions ran either.

**Does it work on pull requests from forks?** Yes, with the read-only workflow above. Never combine `check-command` with `pull_request_target` on untrusted code.

**Can it comment on the pull request?** Yes. Grant `pull-requests: write` and set `comment-on-pr: 'true'`. It keeps one comment up to date. The comment shows file names to everyone who can read the pull request.

**How long does it take?** The whole job took 4 seconds, checkout included, in [our run of 20 December 2026](https://github.com/dmae97/Adaptorch-MCP/actions/runs/50614127479) on a GitHub-hosted `ubuntu-latest` runner. The guard itself needed about 0.2 seconds for a diff of 78 files and 4,257 changed lines, measured three times in one Linux container.

## Send findings to code scanning, or keep a receipt

<details>
<summary><strong>SARIF 2.1.0 and JSON receipt</strong></summary>

Add these inputs under the guard step's `with`. Use new paths inside the workspace. The files stay on the runner unless you publish them.

```yaml
          sarif-file: adaptorch.sarif
          receipt-file: adaptorch-receipt.json
```

SARIF includes finding locations. The receipt holds the base ref, commit SHA, counts and digests, without source code. Its self-digest detects changes against a trusted copy. It does not authenticate the issuer.

For [GitHub code scanning](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file), add `id: prguard` to the guard step, keep `contents: read`, and grant `security-events: write`. Private repositories also need `actions: read`. Check that code scanning is available for your repository and how it treats forks.

```yaml
      - name: Upload findings to GitHub code scanning
        if: ${{ !cancelled() && steps.prguard.outputs.sarif-sha256 != '' }}
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4
        with:
          sarif_file: adaptorch.sarif
```

</details>

## Inputs and outputs

<details>
<summary><strong>Inputs</strong></summary>

| Input | Default | Description |
| --- | --- | --- |
| `fail-on-secrets` | `'true'` | Fail when potential secrets or sensitive files appear in the diff. |
| `fail-on-zero-tests` | `'false'` | Fail when source files change and no test file does. |
| `max-pr-size` | `'off'` | Fail at this size or larger: `off`, `S`, `M`, `L` or `XL`. |
| `comment-on-pr` | `'true'` | Post or update one bot-owned comment. The starter workflow turns this off. |
| `annotations` | `'true'` | Emit inline `::error` and `::warning` annotations. |
| `sarif-file` | none | New workspace-relative path for a SARIF 2.1.0 report. Raw secrets are never written. |
| `receipt-file` | none | New workspace-relative path for the receipt JSON. |
| `check-command` | none | One local command, run with `shell=False`, for example `pytest -q`. |
| `check-timeout-seconds` | `'300'` | Timeout for `check-command`, from `5` to `3600`. |
| `diff-base-ref` | auto | Base ref. Defaults to `origin/${GITHUB_BASE_REF}`, the event base SHA, or `HEAD~1`. |
| `diff-paths`, `diff-exclude` | all, built-in | Comma- or newline-separated relative paths and exclude patterns. |
| `diff-max-bytes` | `'12288'` | Maximum bytes of sanitized diff, from `1024` to `524288`. |
| `github-token` | `${{ github.token }}` | Used only for the optional comment. |
| `api-key` | none | Switches to hosted [AdaptOrch](https://adaptorch.com) runs. Leave it out for the local guard. |
| `include-git-diff` | `'false'` | *Hosted mode only.* Attach the sanitized diff to the request. |
| `prompt`, `run-spec-file`, `context-file`, `resume-run-id` | none | *Hosted mode only.* Choose one of `prompt`, `run-spec-file` or `resume-run-id`. |
| `idempotency-key`, `api-url`, `wait-timeout-seconds`, `poll-interval-seconds`, `verification`, `report-file` | see `action.yml` | *Hosted mode only.* Recovery, polling and report download. |
| `provider`, `provider-model`, `provider-api-key` | none | *Deprecated.* The Action fails with `byok_removed` if you pass them. |

</details>

<details>
<summary><strong>Outputs</strong></summary>

| Output | Description |
| --- | --- |
| `status` | `SUCCEEDED` or `FAILED`, or the server status in hosted mode |
| `pr-size`, `additions`, `deletions` | Size bucket and line counts |
| `diff-files`, `test-files`, `ci-files`, `binary-files` | Changed files by role |
| `secret-alerts` | Number of credential and sensitive-file alerts |
| `check-exit-code` | Exit code of `check-command` |
| `pr-comment-action` | `created`, `updated`, `skipped` or `disabled` |
| `sarif-sha256`, `receipt-sha256` | Digests of the generated files |
| `diff-sha256`, `diff-bytes`, `diff-truncated` | Digest and size of the sanitized diff |
| `pesco-checks` | The seven checks and their states on one line |
| `pesco-topology`, `pesco-risk`, `pesco-reason`, `pesco-plan-json` | Suggested review order, risk tier and the reason for it |
| `pesco-mode` | `local-lite` without an API key |
| `run-id`, `result-status`, `evaluation-status`, `verification-status`, `idempotency-key`, `report-sha256` | *Hosted mode only* |

</details>

<details>
<summary><strong>The seven checks in detail</strong></summary>

| Check | States | What it looks at |
| --- | --- | --- |
| `secret-hygiene` | `PASS` `WARN` `FAIL` | 14 credential patterns and sensitive file names across all changed files, lockfiles included. `.env.example`, `.env.sample` and `.env.template` are allowed. |
| `diff-scope` | `PASS` `WARN` `FAIL` | Changed lines: `XS` up to 10, `S` up to 100, `M` up to 300, `L` up to 800, `XL` above. `L` and `XL` warn. |
| `test-coverage-touch` | `PASS` `WARN` `FAIL` `SKIP` | Source changes against changed test files and net removed test lines. Skipped when no source file changed. |
| `ci-workflow-touch` | `PASS` `WARN` | Edits to `.github/workflows/`, `action.yml`, GitLab CI, CircleCI and Jenkins files. |
| `module-blast-radius` | `PASS` `WARN` | Distinct top-level code modules. Three or more warn. |
| `diff-integrity` | `PASS` `WARN` | Shallow clones and raw diffs above the 4 MiB scan cap, where changes may be missed. |
| `local-check-command` | `PASS` `FAIL` `SKIP` | Exit code of `check-command`, if you set one. |

</details>

<details>
<summary><strong>Suggested review order (<code>pesco-topology</code>)</strong></summary>

The guard also suggests how to review. The suggestion follows fixed rules, with no model involved.

| `pesco-topology` | `pesco-risk` | When | Suggestion |
| --- | --- | --- | --- |
| `SINGLE_PASS` | `LOW` | Small diff, at most 3 files and 2 modules, no CI edit, no alert | Review in one pass |
| `SEQUENTIAL_CHECKLIST` | `MEDIUM` | `M` diff, more than 3 files, a CI edit, or source without a changed test file | Review code and CI first, then tests |
| `PARALLEL_MODULE_SPLIT` | `MEDIUM` or `HIGH` | `L` diff, or 3 or more modules | Split the review by module |
| `ESCALATE_GUARD` | `HIGH` or `BLOCKED` | `XL` diff, an alert, or a failed gate | Resolve the finding or split the pull request |

</details>

<details>
<summary><strong>Security notes</strong></summary>

- `check-command` runs without `AO_*`, `GITHUB_TOKEN`, `GH_TOKEN` and the Actions runtime tokens in its environment. It can still read the workspace and other environment variables. Run only commands you trust.
- On pull requests from forks, GitHub normally issues a read-only token. The optional comment then turns into a notice, and the job summary still works.
- File names from the pull request are escaped in Markdown. Comment updates check that the existing comment belongs to a bot.
- The HTTP client ignores proxy variables, refuses redirects, requires TLS 1.2 or later and limits response sizes. GitHub Enterprise Server works through `GITHUB_API_URL`.
- The Action uses only the Python standard library. [`scripts/check_public_boundary.py`](scripts/check_public_boundary.py) checks the file list and imports on every commit.

</details>

## More from AdaptOrch

- [adaptorch-skills](https://github.com/dmae97/adaptorch-skills): Agent Skills that ask your coding agent which assertions ran, which were skipped and what is still untested.
- [Setup guide](https://adaptorch.com/github-actions/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme) and [review checklist](https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme#github-review) for this Action.
- [AdaptOrch](https://adaptorch.com/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme) is the hosted service for run records. The guard works without it. Its [MCP client](https://github.com/dmae97/Adaptorch-MCP) and [Claude Code plugin](https://github.com/dmae97/adaptorch-claude-plugin) need an account.

Found a pull request it should have flagged? [Open an issue](https://github.com/dmae97/adaptorch-action/issues/new) with a small, redacted diff.

## License

Proprietary. Copyright ClassicMate. See [LICENSE](LICENSE).
