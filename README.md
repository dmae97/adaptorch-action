# AdaptOrch PR Guard

**Your agent's pull request is green. Did it delete the failing test?**

A GitHub Action for people who merge pull requests written by coding agents. It reads the diff on your runner and writes a short report to the job summary. It is free and needs no account, API key or model.

- It **warns** when a pull request adds or edits source lines while its test files lose more lines than they gain, and when source changes but no test file does. It also warns when a workflow file is edited.
- It **fails** the job on strings shaped like credentials and on files such as `.env` or `*.pem`.
- It treats pull requests from Claude Code, Codex, Grok Build (formerly Cursor), Copilot and people the same way.

[Add it](#add-it-in-one-file) · [What it misses](#what-it-catches-and-what-it-misses) · [Why not Gitleaks or Danger?](#pick-the-right-tool) · [Block on a warning](#block-on-a-test-warning) · [Inputs, outputs and checks](#inputs-outputs-and-checks) · [Marketplace](https://github.com/marketplace/actions/adaptorch-pesco-lite-pr-guard)

![A pull request changes a comparison and removes the test that would have failed. The unit tests report OK. AdaptOrch PR Guard marks its test check as WARN because three test lines were removed next to a source change. The job stays green.](assets/pr-guard-example.svg)

This pull request changes `>=` to `>` and removes the test for that case. The remaining test passes, so CI is green. The guard warns.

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
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: dmae97/adaptorch-action@5c718eaf22176a883ed3cf4f0c2bda3567c0d595 # same code as v1.2.1
        with:
          comment-on-pr: 'false'
```

Open a pull request, then go to **Actions → AdaptOrch PR Guard** and open the newest run. The report is on its summary page.

No run yet? Look at the merge box of the pull request. By default GitHub holds the run until someone approves it when the pull request comes from Copilot or from a workflow that uses `GITHUB_TOKEN`. It may do the same for a first-time contributor to a public repository. No run starts while the pull request has a merge conflict.

The job can only read the repository, and it writes no comment. Credential and workflow findings also appear as annotations on the changed files. The two test warnings appear only in the summary, unless you [turn on the comment](#questions).

Keep `fetch-depth: 0`. With the default shallow checkout the guard has no base to compare with and misses the deleted test. `ubuntu-latest` has everything else. A self-hosted runner needs Bash, Git, Python 3.11 or later and runner version 2.327.1 or later. In a container job Git can refuse the checkout because another user owns it. The guard then stops and names the command to run first. The same file is in [`examples/`](examples/adaptorch-pr-guard.yml).

## What the report says

These rows come from running v1.2.1 on the pull request in the picture. The report has [seven checks](#inputs-outputs-and-checks).

| Guard Check | Status | Detail |
| --- | --- | --- |
| `secret-hygiene` | `PASS` | 0 credential patterns or sensitive files detected |
| `diff-scope` | `PASS` | Bounded PR (XS: +1/-4) |
| `test-coverage-touch` | `WARN` | 1 test file(s) touched but net -3 test line(s) removed alongside 1 source file(s) |
| `ci-workflow-touch` | `PASS` | 0 CI workflow files modified |

Read the rows, not only the title. This report is titled `REVIEW` because a check warned, and the job stays green. It shows risk `LOW` because a removed test does not raise the risk.

[Here is a real report](https://github.com/dmae97/Adaptorch-MCP/pull/35#issuecomment-7883508063) from one of our own pull requests, posted as a comment by v1.2.0. That version still wrote `OK` in the title when a check warned. The report warns about size and about the number of modules, and it passes the test check.

The report and some outputs say `PESCO-LITE` or `pesco-`. That is our name for this fixed set of rules. No model is involved.

## What it catches, and what it misses

| In the diff | Result | What still gets through |
| --- | --- | --- |
| An added string shaped like a key from AWS, GitHub, Google, Slack, Stripe, npm, PyPI and others, or any change to a file such as `.env`, `.npmrc`, `*.pem` or `id_rsa` | Job fails | Formats it has no pattern for, such as an AWS secret access key, and a database password of fewer than 8 characters. A key that one commit adds and a later commit removes: the guard reads the final diff, not each commit, and the key stays in the branch history. It never checks whether a key is live, so example keys in test fixtures fail too, and so does `mypassword` in a database address for `localhost`. |
| Source files changed, no test file changed | Warning | It cannot tell whether existing tests already cover the change. |
| Source lines added or edited, and test files lost more lines than they gained | Warning | A skip marker adds a line, and an assertion rewritten in place keeps the line count, so both pass. So does removing source lines together with their test. A pull request that only deletes tests is not checked. A renamed test file can warn although nothing was lost. |
| A GitHub workflow, `action.yml`, or a GitLab CI, CircleCI or Jenkins file changed | Warning | It does not judge whether the edit is safe. Other CI files, such as `azure-pipelines.yml`, count as source. |
| More than 300 changed lines | Warning | A moved file counts all its old lines as removed. Moving one long file can warn, and it can trip `max-pr-size`. |

It recognises a test file by its path: a folder named `test`, `tests`, `spec`, `specs` or `__tests__`, or a name like `test_*`, `*_test.*`, `*.test.*`, `*.spec.*`, `tests.py` or `test.js`. A source file with such a name counts as a test too. Other layouts, such as `Foo.Tests/FooTests.cs` or `login.cy.ts`, count as source.

These do not count as source: CI files, documentation, everything in a top-level `docs/` or `doc/` folder, `.txt` files (`requirements.txt` too), images and other binary files, submodules, repository files such as `.gitignore`, `CODEOWNERS` and `LICENSE`, a few generated types such as `*.min.js`, and the lockfiles of npm, pnpm, Yarn, uv, Poetry, Cargo, Go, Bundler and Composer. Everything else counts as source, `bun.lock` and `Pipfile.lock` included, so a pull request that only edits `package.json` warns too.

The guard does not read binary files. The report says how many there are, without those that `diff-exclude` leaves out. Git also treats UTF-16 text as binary, and any file that `.gitattributes` marks as `binary` or `-diff`, so a key or a removed test in such a file goes unnoticed. Look at any pull request that edits `.gitattributes`.

The guard matches patterns and counts lines. It does not run your tests, and a clean report does not prove that a change is correct. Keep your test suite as a required check.

## Pick the right tool

| You want | Use |
| --- | --- |
| Known keys stopped before they reach GitHub | [Push protection](https://docs.github.com/en/code-security/secret-scanning/introduction/about-push-protection), on by default for your pushes to public repositories |
| Secrets anywhere in your Git history | [TruffleHog](https://github.com/trufflesecurity/trufflehog), or [Gitleaks](https://github.com/gitleaks/gitleaks) and its successor [Betterleaks](https://github.com/betterleaks/betterleaks) |
| Problems inside workflow files | [zizmor](https://github.com/zizmorcore/zizmor) for security, [actionlint](https://github.com/rhysd/actionlint) for syntax and types |
| Your team's own pull request rules, written as code | [Danger](https://github.com/danger/danger-js) |
| A report from your agent on which tests ran and which were skipped | Our [adaptorch-verify](https://github.com/dmae97/adaptorch-skills), an Agent Skill for Codex, Claude Code and Grok Build |
| A quick look at each diff for removed tests, credentials and workflow edits, with nothing to sign up for | This Action |

They work side by side, and the guard does not replace any of them. It is free to use, but it is not open source. The source is public under a [proprietary license](LICENSE).

We also run [AdaptOrch](https://adaptorch.com), a hosted service with paid plans. This Action uses it only if you pass an API key.

## Block on a test warning

A warning does not fail the job. To fail it on either test warning, add `id: prguard` to the guard step and put this step after it:

```yaml
      - name: Fail on a test warning
        if: contains(steps.prguard.outputs.pesco-checks, 'test-coverage-touch=WARN')
        run: exit 1
```

This also stops a pull request that changes source without touching a test, even when existing tests cover it. A dependency update that edits `package.json`, `pyproject.toml` or `go.mod` is one of them. To let it pass, add for example `diff-exclude: 'package.json'` to the guard step. The guard still looks for credentials in that file.

Two inputs can also fail the job. Add them to the guard step, below `with`. Neither one notices a removed test, so keep the step above for that.

```yaml
          fail-on-zero-tests: 'true'  # source changed and no test file did
          max-pr-size: 'XL'           # more than 800 changed lines
```

## Questions

**Does it cost anything?** No. Standard GitHub-hosted runners, such as `ubuntu-latest`, are free for public repositories. In a private repository the job uses your GitHub Actions allowance like any other job.

**Does my diff leave the runner?** No, not with the starter workflow. It makes no AdaptOrch API call. Hosted mode starts only if you pass `api-key`, and even then the diff is attached only with `include-git-diff: 'true'`.

**Can it verify that an agent ran the tests?** No. A file count cannot show that. The optional `check-command` input runs one command, records its exit code and fails the job if it is not 0. An exit code of 0 does not show which assertions ran either. The guard does not show the output of that command, so run your tests in a step of their own if you want to read it.

**What if it flags an example key?** There is no allowlist. Set `fail-on-secrets: 'false'` to turn that failure into a warning. `diff-paths` limits every check to the paths you name. It cannot leave out a folder, and it refuses an entry that starts with `!`. With `diff-paths: src` the guard no longer sees your tests, your workflow files or a `.env` in another folder.

**Does it work on pull requests from forks?** Yes, with the read-only starter workflow. Keep `pull_request` as its event. With `pull_request_target` the checkout holds your default branch instead of the pull request, so the guard stops. Never combine `check-command` with `pull_request_target` on untrusted code.

**Can it comment on the pull request?** Yes. Grant `pull-requests: write` and set `comment-on-pr: 'true'`. It keeps one comment up to date. It lists line counts, the ten files with the most changed lines and the location of up to 25 credential alerts, and everyone who can read the pull request can see it. When a check other than `module-blast-radius` warns or fails, the report ends with one suggested next step and a link to adaptorch.com.

**How long does it take?** Earlier versions of the guard step took 1 or 2 seconds in all 41 pull request runs in two of our repositories, up to 22 December 2026, on GitHub-hosted runners. The whole job depends on the checkout. It took 4 to 7 seconds in a repository with about 140 commits ([a run](https://github.com/dmae97/Adaptorch-MCP/actions/runs/50614127479)) and 20 to 85 seconds in one with about 19,600 commits ([a run](https://github.com/dmae97/omk/actions/runs/50955771993)). Waiting for a runner is not included.

**How do I remove it?** Delete `.github/workflows/adaptorch-pr-guard.yml`. If you made it a required check, remove it from the branch rule first.

## Export the result as SARIF or JSON

<details>
<summary><strong>SARIF 2.1.0 and JSON receipt</strong></summary>

Add these inputs under the guard step's `with`. Use new paths inside the workspace. The files stay on the runner unless you publish them.

```yaml
          sarif-file: adaptorch.sarif
          receipt-file: adaptorch-receipt.json
```

SARIF lists up to 25 credential findings, workflow edits, source changes without a changed test file, and incomplete diffs, each with a location. The deleted-test, size and module warnings are not in it.

The receipt is a small JSON record of the run: base ref, checked-out commit, counts and digests, without source code. On `pull_request` the commit is GitHub's merge commit. It is not signed, so it does not show who made it.

The receipt also stores a hash of its own content, which is the `receipt-sha256` output. If you kept that output, this command prints the same value for an unchanged copy:

```sh
jq -cjS 'del(.receipt_sha256)' adaptorch-receipt.json | sha256sum
```

For [GitHub code scanning](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file), add `id: prguard` to the guard step, keep `contents: read`, and grant `security-events: write`. Private repositories also need `actions: read`. Check that code scanning is available for your repository and how it treats forks.

```yaml
      - name: Upload findings to GitHub code scanning
        if: ${{ !cancelled() && steps.prguard.outputs.sarif-sha256 != '' }}
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4
        with:
          sarif_file: adaptorch.sarif
```

</details>

## Inputs, outputs and checks

<details>
<summary><strong>Inputs</strong></summary>

| Input | Default | Description |
| --- | --- | --- |
| `fail-on-secrets` | `'true'` | Fail when potential secrets or sensitive files appear in the diff. |
| `fail-on-zero-tests` | `'false'` | Fail when source files change and no test file does. |
| `max-pr-size` | `'off'` | Fail at this size or larger: `off`, `S`, `M`, `L` or `XL`. |
| `comment-on-pr` | `'true'` | Post or update one bot-owned comment. The starter workflow turns this off. |
| `annotations` | `'true'` | Show credential findings, workflow edits and shallow clones as annotations. |
| `sarif-file` | none | New workspace-relative path for a SARIF 2.1.0 report. A credential finding names the file, line and pattern, not the matched text. |
| `receipt-file` | none | New workspace-relative path for the receipt JSON. |
| `check-command` | none | One local command, run with `shell=False`, for example `pytest -q`. |
| `check-timeout-seconds` | `'300'` | Time limit for `check-command`, from `5` to `3600`. If the command ends but leaves a process that still holds its output, the guard waits up to 10 more seconds, stops what is left of the command's process group and keeps the command's exit code. |
| `diff-base-ref` | auto | Base ref, for example `origin/release`. Defaults to `origin/${GITHUB_BASE_REF}`, the base commit of the event, or `HEAD~1`. With `HEAD~1` the guard reads only the changes since the commit before, and the report says so. |
| `diff-paths`, `diff-exclude` | all, common lockfiles | Comma- or newline-separated relative paths to check, and patterns for files that only `secret-hygiene` should see, such as `vendor/*`. A folder name alone, such as `vendor`, matches nothing as a pattern. Files outside `diff-paths` are not scanned at all. |
| `diff-max-bytes` | `'12288'` | Maximum bytes of the redacted diff that is hashed, or sent in hosted mode, from `1024` to `524288`. The checks still read the full diff, up to 4 MiB. |
| `github-token` | `${{ github.token }}` | Used only for the optional comment. |
| `api-key` | none | Switches to hosted [AdaptOrch](https://adaptorch.com) runs. The local checks then do not run, so a credential in the diff does not fail the job. Leave it out for the local guard. |
| `include-git-diff` | `'false'` | *Hosted mode only.* Attach the diff to the request. Sensitive files are left out, and text that matches a credential pattern is replaced. Other secrets are sent as they are, for example the value after `DB_PASSWORD=`. |
| `prompt`, `run-spec-file`, `context-file`, `resume-run-id` | none | *Hosted mode only.* Choose one of `prompt`, `run-spec-file` or `resume-run-id`. |
| `idempotency-key`, `api-url`, `wait-timeout-seconds`, `poll-interval-seconds`, `verification`, `report-file` | see `action.yml` | *Hosted mode only.* Recovery, polling and report download. |
| `provider`, `provider-model`, `provider-api-key` | none | *Deprecated.* The Action fails with `byok_removed` if you pass them. |

</details>

<details>
<summary><strong>Outputs</strong></summary>

| Output | Description |
| --- | --- |
| `status` | `SUCCEEDED` or `FAILED`, or the server status in hosted mode |
| `pr-size`, `additions`, `deletions` | Size bucket and line counts, without lockfiles and sensitive files |
| `diff-files`, `test-files`, `ci-files`, `binary-files` | Changed files by role, without lockfiles and sensitive files |
| `secret-alerts` | Number of credential and sensitive-file alerts. The report lists the first 25. |
| `check-exit-code` | Exit code of `check-command`. `124` means that it ran out of time, `126` that it could not be started and `127` that the program was not found. |
| `pr-comment-action` | `created`, `updated`, `skipped` or `disabled` |
| `sarif-sha256` | SHA-256 of the SARIF file |
| `receipt-sha256` | The hash stored in the receipt, computed without that field. It is not the SHA-256 of the file. |
| `diff-sha256`, `diff-bytes`, `diff-truncated` | Digest and size of the redacted diff |
| `pesco-checks` | The seven checks and their states on one line |
| `pesco-topology`, `pesco-risk`, `pesco-reason`, `pesco-plan-json` | Suggested review order, risk tier and the reason for it |
| `pesco-mode` | `local-lite` without an API key |
| `run-id`, `result-status`, `evaluation-status`, `verification-status`, `idempotency-key`, `report-sha256` | *Hosted mode only* |

</details>

<details>
<summary><strong>The seven checks in detail</strong></summary>

| Check | States | What it looks at |
| --- | --- | --- |
| `secret-hygiene` | `PASS` `WARN` `FAIL` | 14 credential patterns on added lines, lockfiles included, and any change to a sensitive file, deletion included: `.env` and `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `id_rsa` and `id_ed25519`, also with an extension (`id_rsa.pub` too), `.npmrc`, `.pypirc`, `.netrc`, `credentials.json`, `service-account*.json`, and YAML, JSON, TOML or INI files with `secrets` or `credentials` in the path, except workflow files. Templates pass by name, and their added lines are scanned: `.env.example` or `.env.local.example`, and the same with `sample`, `template`, `dist`, `schema` or `defaults` at the end. A database address passes when its password is a plain variable, such as `${DB_PASSWORD}`, or a placeholder, such as `<password>`, `YOUR_PASSWORD` or `********`. A variable with a default, such as `${DB_PASSWORD:-secret}`, fails, because the default can be a real password. The rule does not see a default that is written with spaces. |
| `diff-scope` | `PASS` `WARN` `FAIL` | Added plus removed lines, without lockfiles. A moved file counts its old lines as removed. Sizes: `XS` up to 10, `S` up to 100, `M` up to 300, `L` up to 800, `XL` above. `L` and `XL` warn. |
| `test-coverage-touch` | `PASS` `WARN` `FAIL` `SKIP` | Source changes against changed test files, and net removed test lines when source lines were added. Skipped when no source file changed. |
| `ci-workflow-touch` | `PASS` `WARN` | Edits to `.github/workflows/`, `action.yml`, GitLab CI, CircleCI and Jenkins files. |
| `module-blast-radius` | `PASS` `WARN` | Distinct folders of the changed files, without tests and documentation: the first folder of a path, or the second one under `src`, `packages`, `apps`, `lib` and `services`. Images and other binary files count. Three or more warn. |
| `diff-integrity` | `PASS` `WARN` | Warns when a shallow clone leaves no base to compare with, and when the raw diff is above the 4 MiB scan cap. It does not notice every shallow clone, so use `fetch-depth: 0`. It also says when only some paths or only the changes since `HEAD~1` were scanned, and how many binary files were not read. |
| `local-check-command` | `PASS` `FAIL` `SKIP` | Exit code of `check-command`, if you set one. |

</details>

<details>
<summary><strong>Suggested review order (<code>pesco-topology</code>)</strong></summary>

The guard also suggests how to review. The suggestion follows fixed rules, with no model involved.

| `pesco-topology` | `pesco-risk` | When | Suggestion |
| --- | --- | --- | --- |
| `SINGLE_PASS` | `LOW` | Small diff, at most 3 files and 2 modules, no CI edit, no alert | Review in one pass |
| `SEQUENTIAL_CHECKLIST` | `MEDIUM` | `M` diff, more than 3 files, a CI edit, or source without a changed test file | Review the code and its tests first, then confirm CI and the test run |
| `PARALLEL_MODULE_SPLIT` | `MEDIUM` or `HIGH` | `L` diff, or 3 or more modules | Split the review by module |
| `ESCALATE_GUARD` | `HIGH` or `BLOCKED` | `XL` diff, an alert, or a failed gate | Resolve the finding or split the pull request |

</details>

<details>
<summary><strong>Security notes</strong></summary>

- `check-command` runs without `AO_*`, `GITHUB_TOKEN`, `GH_TOKEN` and the Actions runtime tokens in its environment. It can still read the workspace and other environment variables. Run only commands you trust.
- On pull requests from forks, GitHub normally issues a read-only token. The optional comment then turns into a notice, and the job summary still works.
- File names from the pull request are escaped in Markdown. Comment updates check that the existing comment belongs to a bot.
- The HTTP client ignores proxy variables, refuses redirects, requires TLS 1.2 or later and limits response sizes. Comments go to the server in `GITHUB_API_URL`. We have not tested GitHub Enterprise Server.
- The Action uses only the Python standard library. [`scripts/check_public_boundary.py`](scripts/check_public_boundary.py) checks the file list and imports in CI, on every pull request and every push to `main`.

</details>

## More from AdaptOrch

- [adaptorch-skills](https://github.com/dmae97/adaptorch-skills): Agent Skills that ask your coding agent which assertions ran, which were skipped and what is still untested.
- [Review checklist](https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme#github-review) for pull requests from coding agents.
- [AdaptOrch](https://adaptorch.com/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme) is our hosted service for run records, with paid plans. The guard works without it. Its [MCP client and Claude Code plugin](https://github.com/dmae97/Adaptorch-MCP) need an account.

Found a pull request it should have flagged? [Open an issue](https://github.com/dmae97/adaptorch-action/issues/new) with a small, redacted diff.

## License

Proprietary, with public source. Copyright ClassicMate. The files may not be modified or redistributed. See [LICENSE](LICENSE).
