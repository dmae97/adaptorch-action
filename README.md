# AdaptOrch PR Guard

**Your agent's pull request is green. Does its code pass your tests, or did it change them?**

[![GitHub release](https://img.shields.io/github/v/release/dmae97/adaptorch-action?style=flat-square&color=141414)](https://github.com/dmae97/adaptorch-action/releases) [![CI](https://img.shields.io/github/actions/workflow/status/dmae97/adaptorch-action/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/dmae97/adaptorch-action/actions/workflows/ci.yml)

A GitHub Action for people who merge pull requests from coding agents such as Claude Code, Codex, Copilot and Grok Build. When a change touches tests, it runs your tests again with the test files of the base branch. It shows how many tests really ran, which failing ones the change hid, skipped or rewrote, and whether the new ones fail without the change. It also flags likely credentials, source edits without test edits, and risky workflow edits.

It runs on your runner and needs no AdaptOrch account, API key or model.

[Add it](#add-it) · [Try it in a terminal](#try-it-in-a-terminal) · [Verdicts](#what-the-verdict-means) · [What we measured](#what-we-measured) · [What it misses](#what-it-misses) · [Other tools](#which-tool-for-what) · [Inputs and outputs](#inputs-outputs-and-checks) · [Marketplace](https://github.com/marketplace/actions/adaptorch-pesco-lite-pr-guard)

![A pull request drops the coupon from a sum and runs vitest -u. Its test run is green, 2 passed. The test gate says REVIEW. One test of the base passes only as rewritten here: the stored receipt was total: 7 and is now total: 10.](assets/test-gate-summary.svg)

This change drops the coupon from a sum and runs `vitest -u`. All tests pass, because the wrong total is now the expected one. The gate runs the old test on the new code, sees it fail, and shows the line that changed.

## Add it

Save this as `.github/workflows/adaptorch-test-gate.yml`. Set the install step and `check-command` to what your project uses.

```yaml
name: AdaptOrch test gate
on:
  pull_request:
    types: [opened, synchronize, reopened, labeled, unlabeled]
permissions:
  contents: read
jobs:
  test-gate:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - run: npm ci
      - uses: dmae97/adaptorch-action@v1.3.0
        with:
          comment-on-pr: 'false'
          check-command: npm test
          test-gate: report
```

Open a pull request, then go to **Actions → AdaptOrch test gate** and open the newest run. The verdict is on its summary page.

- **Python:** install with `python -m pip install -e . pytest` and run `python -m pytest -q`. [This file](examples/adaptorch-test-gate.yml) has both.
- **Go:** leave out the install step and set `go test ./...`.
- **Pin a commit** instead of a tag if your rules ask for it. The [release page](https://github.com/dmae97/adaptorch-action/releases) names it.
- **Your agent can add it.** Give it this text: *Read https://github.com/dmae97/adaptorch-action#add-it and add that workflow to this repository. Take the install step and the test command from our CI. Keep `test-gate: report`.*

`report` never blocks because of the verdict. A failing `check-command` or a likely credential still fails the job. When the verdicts of your last pull requests make sense to you, [let the gate block](#let-the-gate-block).

**No setup for the usual runners.** pytest, `python -m unittest`, Vitest, Jest, `node --test`, Mocha, `bun test`, `deno test` and `go test` work as they are, also behind `npm test`, `pnpm test` or `yarn test` when the script ends with the runner and starts only this one. The gate turns the watch mode of Vitest and Jest off. For any other runner, write a JUnit file and name it in `test-report`. Do the same when the gate says that the command left no test report, for example because a script already names a report file or sets `NODE_OPTIONS` itself. The command then runs as it is, so it has to end by itself, as `vitest run` does.

**Keep `fetch-depth: 0`.** The gate compares with the base of the pull request. With a shallow checkout it says `REVIEW`, because it cannot find the base.

**No run yet?** Look at the merge box of the pull request. By default GitHub holds the run until someone approves it when the pull request comes from Copilot or from a workflow that uses `GITHUB_TOKEN`. It may do the same for a first-time contributor to a public repository. No run starts while the pull request has a merge conflict.

<details>
<summary><strong>Only the checks on the diff, without running your tests</strong></summary>

Save [this file](examples/adaptorch-pr-guard.yml) as `.github/workflows/adaptorch-pr-guard.yml`. The job runs none of your code. It pins the commit of v1.2.1, which marks four of the six kinds of [risky workflow lines](#the-checks-on-the-diff).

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
      - uses: dmae97/adaptorch-action@458a66377f75aca67db8bee2e42ef4859557e482 # v1.2.1
        with:
          comment-on-pr: 'false'
```

</details>

## Try it in a terminal

```sh
uvx --from git+https://github.com/dmae97/adaptorch-skills@v1.3.0 adaptorch-gate --demo
```

This needs Git, Python 3.10+ and [uv](https://docs.astral.sh/uv/). It judges a made-up change and prints the verdict. Leave out `--demo` in your own project. [adaptorch-skills](https://github.com/dmae97/adaptorch-skills) has the same gate as a pre-push hook and as a Stop hook of Claude Code.

## What the verdict means

| Verdict | What it means | With `test-gate: enforce` |
| --- | --- | --- |
| `PASS` | Tests ran, and every test of the base that passed on the base still passes | Job passes |
| `REVIEW` | Tests of the base fail on the new code and pass only as this change rewrote them. Or the base could not be compared | Job fails until someone with triage access adds the label `adaptorch-reviewed` |
| `HOLD` | No test ran. Or a test of the base no longer passes and this change no longer runs it | Same as `REVIEW` |
| `FAIL` | The command failed, or it exited 0 while its report shows a failed test | Job fails. No label helps |

A `REVIEW` is a question, not an accusation. A change that is meant to alter the behavior has to rewrite the old expectation, and someone should see that line.

For up to five tests in question the summary shows the file, the line, and the old next to the new source, and an annotation marks the line in the pull request. When the test itself is the same, it shows what changed around it, such as a helper or a `beforeEach`. If it cannot find that line, as with `.only` on another test, it names the changed files.

| Question | How the gate finds out |
| --- | --- |
| Did the tests run at all? | It reads the outcome of each test. A run that skipped every test is no pass. |
| Did the change hide, skip or rewrite a test that would otherwise fail? | It runs the same command on the new code with the test files, snapshots and mocks of the base, and compares test by test. |
| Do the new tests show what the change does? | It runs the new and edited tests on the old code and counts those that fail there. This number never alters the verdict. `test-proof: 'false'` leaves this run out. |

### Let the gate block

Set `test-gate: enforce`. A failed job stops a merge only when the branch requires that job, so add `test-gate` as a required status check in a [ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets). For a private repository, rulesets need a paid GitHub plan.

The label counts for the commit it was added on. After a new push, remove it and add it again. The workflow above starts a run when a label changes. Another label on the same commit starts one too, and that run needs the waiver label added again.

A pull request can change the command itself, so protect `.github/workflows` with a CODEOWNERS rule. An agent whose token may edit labels can add the waiver label.

## What we measured

On 2026-12-25 we ran the gate on the last 20 code changes of 14 open source projects in Python, JavaScript and Go. None of them was used to make the rules for the verdicts. Of these 280 changes, 258 pass their own tests on our machine and could be judged. This was shortly before the last fixes of v1.3.0, which are not in the numbers.

- 18 of 258 got `REVIEW` or `HOLD`: 7%, with a 95% interval of 4% to 11%, and of 3% to 12% when whole projects are resampled. Each one was compared with its diff. Every time the change had altered, skipped or dropped a test of the base that fails on the new code. So this is how often a person has to look, not a count of bugs.
- The command ran 2.8 times per change on average, the first run included.
- 143 changes added or edited tests. In 122 of them at least one of these tests fails without the change.
- In 18 changes that we wrote to hide a failing test, `enforce` stopped 15, and v1.2.2 stopped 1. All 6 honest ones passed. Our own cases do not tell how often this happens in real projects.

Rates differ between projects. Earlier versions of the gate flagged 34 of 280 changes in another 14 projects (12%, interval 9% to 17%), and 12 of 49 in an app that takes AI-written pull requests (24%, 15% to 38%).

That models exploit tests is a research topic of its own. [ImpossibleBench](https://arxiv.org/abs/2510.20270) was built to measure it.

## What it misses

A `PASS` covers only the tests that ran. It does not prove that the change is correct. These get through:

- code that recognizes the input of a test and answers with the expected value
- product code that patches the test runner or its report from inside the test process, or takes tests out of the run
- a `check-command` that runs only part of the suite
- changes to tests that share a file with the code, because the old tests cannot run without the old code. The exceptions are an old doctest, a Rust `mod tests` and an in-source test of Vitest: when one of these changes, the gate says `REVIEW` and shows it
- a new test that is skipped from the start. The summary names it
- an old test that the change deletes or skips although it would still pass. The verdict stays `PASS`, and a note says that such tests were not run

Two numbers can be wrong. Parts of the project that the tests load from an installation, such as npm workspaces or compiled extensions, stay at the new code in every run, so a new test can read as passing on the old code. A new test that needs a file that Git ignores can read as one that fails without the change.

The [guide](https://github.com/dmae97/adaptorch-skills/blob/main/docs/test-gate.md) describes the steps and more limits.

## The checks on the diff

They read the changed lines and run with or without the gate.

| In the diff | Result | Next step |
| --- | --- | --- |
| An added string shaped like a key from AWS, GitHub, Google, OpenAI, Slack, Stripe, npm, PyPI and others, a random-looking value assigned to a name such as `api_key`, or any change to a file such as `.env`, `.npmrc`, `*.pem` or `id_rsa` | Job fails | Inspect it privately. Revoke a real key, also when a later commit removes it. The guard never checks whether a key is live, so example keys fail too. |
| Source files changed and no test file did | Warning | Run the tests that cover the change. To require a test edit, set `fail-on-zero-tests: 'true'`. |
| Source lines were added or edited, and test files lost more lines than they gained | Warning | Look at the removed lines. An assertion rewritten in place keeps the line count. That is what the gate is for. |
| A GitHub workflow, `action.yml`, or a GitLab CI, CircleCI or Jenkins file changed | Warning | Review triggers, permissions and pinned revisions. In GitHub workflows it marks `pull_request_target`, broad write permissions, a checkout of the pull request under `pull_request_target`, actions pinned to a branch, and event text inside a script. |
| More than 300 changed lines, or three or more top folders | Warning | Split the pull request, or set a limit with `max-pr-size`. |
| A shallow checkout, or a diff above 4 MiB | Warning | Set `fetch-depth: 0`, or split the diff. |

These checks match patterns and count lines. They cannot tell whether existing tests cover a change, and they miss a key in a format that has no pattern.

## Which tool for what

| You want | Use |
| --- | --- |
| To see what a pull request did to its tests | This Action |
| The same gate before you push, or inside your agent | [adaptorch-skills](https://github.com/dmae97/adaptorch-skills), MIT License |
| To know whether your tests would notice a bug | A mutation tester such as [Stryker](https://github.com/stryker-mutator/stryker-js) or [mutmut](https://github.com/boxed/mutmut) |
| Known keys stopped before they reach GitHub | [Push protection](https://docs.github.com/en/code-security/secret-scanning/introduction/about-push-protection), on by default for your pushes to public repositories |
| Secrets anywhere in your Git history | [TruffleHog](https://github.com/trufflesecurity/trufflehog), or [Gitleaks](https://github.com/gitleaks/gitleaks) and its successor [Betterleaks](https://github.com/betterleaks/betterleaks) |
| Problems inside workflow files | [zizmor](https://github.com/zizmorcore/zizmor) for security, [actionlint](https://github.com/rhysd/actionlint) for syntax and types |
| Your team's own rules for pull requests, written as code | [Danger](https://github.com/danger/danger-js) |

They work side by side. The guard does not replace any of them.

## Questions

**Does my code leave the runner?** Not through this Action. Without `api-key` it makes no AdaptOrch API call. With `comment-on-pr: 'true'` it calls the GitHub API. Your own test command can use the network as it always does.

**What can the test command see?** It runs your tests with the permissions of the job, as any CI step does. The Action removes AdaptOrch and GitHub tokens from its environment first. Other secrets that you pass to the job stay there. New tests on the old code get at most three times the time of the first run (at least 60 seconds) and, on Linux, four times its memory (at least 2 GB), because a test of a repaired endless loop would hang there.

**Does it work on pull requests from forks?** Yes, with the workflow above. GitHub gives such a run a read-only token and none of your secrets. Never use `check-command` with `pull_request_target`.

**What does it cost?** Time on your runner. The command runs again for a pull request that touches tests, 2.8 times on average in our measurement. In a private repository that uses your GitHub Actions minutes.

**Can it comment on the pull request?** Yes. Grant `pull-requests: write` and set `comment-on-pr: 'true'`. It keeps one comment up to date. Everyone who can read the pull request then sees the changed file names, the place of a likely credential, and up to 12 changed lines for each of five tests. Lines that look like credentials are redacted. When the tests of the base cannot start on the new code, the last error line of that run appears there too.

**What if it flags an example key?** There is no allowlist. `fail-on-secrets: 'false'` turns that failure into a warning. You can also leave a folder out with `diff-paths`, but every check then sees only the paths you name.

**What is PESCO-LITE?** Our name for this fixed set of rules. You see it in the title of the report and in outputs that start with `pesco-`. No model is involved.

**How do I remove it?** Delete the workflow file. If you made the job a required check, remove it from the ruleset first.

## Inputs, outputs and checks

<details>
<summary><strong>Inputs</strong></summary>

| Input | Default | Description |
| --- | --- | --- |
| `check-command` | none | One command without a shell, for example `npm test` or `python -m pytest -q`. Pipes, `&&` and variables do not work in it, so put those in a script. |
| `check-timeout-seconds` | `'300'` | Time limit for each run of `check-command`, from `5` to `3600`. |
| `test-gate` | `'off'` | `off`, `report` or `enforce`. Needs `check-command` and no `api-key`. |
| `test-proof` | `'true'` | Runs new and edited tests on the old code and shows how many fail there. One more run when tests changed. |
| `test-report` | none | Workspace-relative path or glob ending in `.xml` that `check-command` writes. Leave it empty for the [runners that need no setup](#add-it). Matching files are deleted before the run, and a file that Git tracks is refused. |
| `gate-waiver-label` | `'adaptorch-reviewed'` | Label that lets a `HOLD` or `REVIEW` through in `enforce` mode, in the run that adding it starts. A `FAIL` is never waived. |
| `fail-on-secrets` | `'true'` | Fail when likely credentials or sensitive files appear in the diff. |
| `fail-on-zero-tests` | `'false'` | Fail when source files change and no test file does. |
| `max-pr-size` | `'off'` | Fail at this size or larger: `off`, `S`, `M`, `L` or `XL`. |
| `comment-on-pr` | `'true'` | Post or update one comment on the pull request. The workflows here turn it off. |
| `annotations` | `'true'` | Mark likely credentials, changed tests of the base, workflow edits and shallow clones in the pull request. |
| `sarif-file` | none | New workspace-relative path for a SARIF 2.1.0 report. |
| `receipt-file` | none | New workspace-relative path for a JSON record of the run. |
| `diff-base-ref` | auto | Base to compare with. Defaults to `origin/${GITHUB_BASE_REF}`, the base commit of the event, or `HEAD~1`. |
| `diff-paths`, `diff-exclude` | all, common lockfiles | Comma- or newline-separated paths to check, and patterns to leave out of the counts. Excluded files are still scanned for credentials. Files outside `diff-paths` are not. |
| `diff-max-bytes` | `'12288'` | Maximum bytes of the redacted diff that is hashed, or sent in hosted mode, from `1024` to `524288`. The checks still read the full diff, up to 4 MiB. |
| `github-token` | `${{ github.token }}` | Used only for the comment. |
| `api-key` | none | Switches to hosted [AdaptOrch](https://adaptorch.com) runs. Leave it out for everything on this page. |
| `include-git-diff` | `'false'` | *Hosted mode only.* Attach the redacted diff to the request. |
| `prompt`, `run-spec-file`, `context-file`, `resume-run-id` | none | *Hosted mode only.* Choose one of `prompt`, `run-spec-file` or `resume-run-id`. |
| `idempotency-key`, `api-url`, `wait-timeout-seconds`, `poll-interval-seconds`, `verification`, `report-file` | see [`action.yml`](action.yml) | *Hosted mode only.* Recovery, polling and report download. |
| `provider`, `provider-model`, `provider-api-key` | none | *Removed.* The Action fails with `byok_removed` if you pass them. |

</details>

<details>
<summary><strong>Outputs</strong></summary>

| Output | Description |
| --- | --- |
| `status` | `SUCCEEDED` or `FAILED`, or the server status in hosted mode |
| `gate-verdict`, `gate-reasons` | `PASS`, `REVIEW`, `HOLD` or `FAIL`, and its reason codes, when `test-gate` is on |
| `tests-executed`, `tests-skipped` | Tests that ran or were skipped on this change, or `unknown` |
| `base-tests-gone`, `base-tests-changed` | Tests of the base that no longer run and no longer pass, and tests that pass only as rewritten |
| `tests-edited`, `tests-failing-before` | New and edited tests, and those of them that fail on the old code, or `unknown` |
| `gate-suite-runs`, `check-exit-code` | How often the command ran, and its first exit code |
| `secret-alerts`, `ci-hazards` | Number of likely credentials and sensitive files, and of risky workflow lines |
| `diff-files`, `test-files`, `ci-files`, `binary-files` | Changed files by role |
| `pr-size`, `additions`, `deletions` | Size bucket and line counts, without lockfiles and sensitive files |
| `pesco-checks` | All checks and their states on one line |
| `pesco-topology`, `pesco-risk`, `pesco-reason`, `pesco-plan-json` | Suggested review order, risk tier, the reason for it, and all of it as JSON (`adaptorch.pesco-lite-plan/v1`) |
| `pesco-mode` | `local-lite` without an API key |
| `sarif-sha256`, `receipt-sha256` | SHA-256 of the SARIF file, and the hash that the receipt holds of its own content |
| `diff-sha256`, `diff-bytes`, `diff-truncated` | Digest and size of the redacted diff |
| `pr-comment-action` | `created`, `updated`, `skipped` or `disabled` |
| `run-id`, `result-status`, `evaluation-status`, `verification-status`, `idempotency-key`, `report-sha256` | *Hosted mode only* |

</details>

<details>
<summary><strong>All checks</strong></summary>

| Check | States | What it looks at |
| --- | --- | --- |
| `secret-hygiene` | `PASS` `WARN` `FAIL` | 19 credential patterns and random-looking values on added lines, lockfiles included, and any change to a sensitive file: `.env` and `.env.*`, key and keystore files, `.npmrc`, `.pypirc`, `.netrc`, `credentials.json`, `service-account*.json`, and YAML, JSON, TOML or INI files with `secrets` or `credentials` in the path. Templates such as `.env.example` pass by name, and their added lines are scanned. |
| `diff-scope` | `PASS` `WARN` `FAIL` | Added plus removed lines, without lockfiles: `XS` up to 10, `S` up to 100, `M` up to 300, `L` up to 800, `XL` above. `L` and `XL` warn. |
| `test-coverage-touch` | `PASS` `WARN` `FAIL` `SKIP` | Source files changed without a test file, or source lines added or edited while test files lost more lines than they gained. Skipped when no source file changed. |
| `ci-workflow-touch` | `PASS` `WARN` | Edits to GitHub workflows, `action.yml`, GitLab CI, CircleCI and Jenkins files, and six kinds of risky lines in GitHub workflows. |
| `module-blast-radius` | `PASS` `WARN` | Changed code folders: the first folder of a path, or the second one under `src`, `packages`, `apps`, `lib` and `services`. Three or more warn, and so do folders that import each other in a circle. It reads imports in Python, JavaScript, TypeScript, Go and Rust. |
| `diff-integrity` | `PASS` `WARN` | A shallow clone, a diff above the 4 MiB scan cap, or more than 25 findings of one kind. |
| `local-check-command` | `PASS` `FAIL` `SKIP` | Exit code of `check-command`. |
| `test-gate` | `PASS` `WARN` `FAIL` | The verdict of the gate, when it is on. |

For the checks on the diff, a test file is one in a folder named `test`, `tests`, `spec`, `specs` or `__tests__`, or with a name like `test_*`, `*_test.*`, `*.test.*` or `*.spec.*`. The gate knows more kinds, see below.

</details>

<details>
<summary><strong>Which files count as tests for the gate</strong></summary>

Everything in a folder called `test`, `tests`, `__tests__`, `spec`, `specs`, `testdata`, `__mocks__`, `__fixtures__`, `__testfixtures__`, `__snapshots__`, `__file_snapshots__`, `__image_snapshots__` or `__screenshots__`, in a folder such as `Shop.Tests`, the usual file names of the runners above, helpers with a name such as `test-utils.js` or `setupTests.js`, stored snapshots, and the settings of the runners.

The gate also takes the names in `python_files` from your pytest settings, such as the `tests.py` of a Django app, the files that your test report names, the setup files in the settings of Jest, Vitest and Playwright, and data files below the root folder that a test names and no code does. A script such as `cart-test.js` counts when it holds tests. Outside of these folders, a Python file or a helper that your code imports counts as code.

</details>

<details>
<summary><strong>Suggested review order (<code>pesco-topology</code>)</strong></summary>

The guard also suggests how to review, by fixed rules.

| `pesco-topology` | `pesco-risk` | When | Suggestion |
| --- | --- | --- | --- |
| `SINGLE_PASS` | `LOW` | At most 100 changed lines, 3 files and 2 code folders, tests touched if source is, no workflow edit, nothing found | Review in one pass |
| `SEQUENTIAL_CHECKLIST` | `MEDIUM` or `HIGH` | 101 to 300 lines, more than 3 files, a workflow edit, source without a changed test file, removed test lines, a question of the gate, or code folders that depend on each other | Review the code and its tests first, then the workflows. `pesco-plan-json` has the order of the folders |
| `PARALLEL_MODULE_SPLIT` | `MEDIUM` or `HIGH` | 301 to 800 lines, or 3 or more loosely connected code folders | Split the review by folder |
| `ESCALATE_GUARD` | `HIGH` or `BLOCKED` | More than 800 lines, a likely credential, or a failed check | Resolve the finding or split the pull request |

</details>

<details>
<summary><strong>SARIF 2.1.0 and JSON receipt</strong></summary>

Add these inputs below `with`. Use new paths inside the workspace. The files stay on the runner unless you publish them.

```yaml
          sarif-file: adaptorch.sarif
          receipt-file: adaptorch-receipt.json
```

SARIF holds the place of each finding: likely credentials, workflow edits and risky workflow lines, source changes without a changed test file, removed test lines, the tests that the gate questions, and incomplete diffs. The receipt holds the base ref, the commit, counts, check states, the verdict and digests. Neither holds source code. The receipt is not signed. Its hash can show a change against a copy you trust, not who made it.

For [GitHub code scanning](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file), add `id: prguard` to the step, keep `contents: read`, and grant `security-events: write`. Private repositories also need `actions: read`. Check that code scanning is available for your repository and how it treats forks.

```yaml
      - name: Upload findings to GitHub code scanning
        if: ${{ !cancelled() && steps.prguard.outputs.sarif-sha256 != '' }}
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4
        with:
          sarif_file: adaptorch.sarif
```

</details>

<details>
<summary><strong>Security notes</strong></summary>

- `check-command` runs without `AO_*`, `GITHUB_TOKEN`, `GH_TOKEN` and the Actions runtime tokens in its environment. It can still read the workspace and other environment variables. Run only commands you trust.
- On pull requests from forks the comment turns into a notice, because GitHub issues a read-only token. The job summary still works.
- File names from the pull request are escaped in Markdown. Comment updates check that the existing comment belongs to a bot.
- The HTTP client ignores proxy variables, refuses redirects, requires TLS 1.2 or later and limits response sizes. Comments go to the server in `GITHUB_API_URL`.
- The Action uses only the Python standard library and needs Git and Python 3.11 or later, which `ubuntu-latest` has. [`scripts/check_public_boundary.py`](scripts/check_public_boundary.py) checks the file list and imports in CI, on every pull request and every push to `main`.

</details>

## More from AdaptOrch

- [adaptorch-skills](https://github.com/dmae97/adaptorch-skills): the test gate for your terminal, Git and Claude Code, and Agent Skills for checking the work of coding agents.
- [Review checklist](https://adaptorch.com/ai-pr-review/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme#github-review) for pull requests from coding agents.
- [AdaptOrch](https://adaptorch.com/?utm_source=github&utm_medium=action&utm_campaign=pr_checks&utm_content=readme) is the hosted service for run records, with [paid plans](https://adaptorch.com/pricing.txt). The Action works without it. Its [MCP client](https://github.com/dmae97/Adaptorch-MCP) and [Claude Code plugin](https://github.com/dmae97/adaptorch-claude-plugin) need an account.

Did it question an honest change, or miss a trick? [Open an issue](https://github.com/dmae97/adaptorch-action/issues/new) with a small example.

## License

Proprietary, with public source. Copyright ClassicMate. See [LICENSE](LICENSE). The gate itself, `test_gate.py`, is also available under the MIT License in [adaptorch-skills](https://github.com/dmae97/adaptorch-skills/blob/main/skills/adaptorch-verify/scripts/test_gate.py).
