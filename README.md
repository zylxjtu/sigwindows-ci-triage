# sigwindows-ci-triage

Watches the [sig-windows-signal](https://testgrid.k8s.io/sig-windows-signal) TestGrid dashboard and files one issue
per new root cause. When a fix is clear, the Copilot coding agent writes it in a fork. The fix is then checked with
the real SIG Windows Prow presubmits through a quiet draft PR upstream, and failures go back to Copilot until the
checks pass or a human takes over. You review and submit the result.

The triage and fix workflows run with
[GitHub Agentic Workflows (gh-aw)](https://github.com/github/gh-aw). Their investigation prompt
is adapted from the [CI Doctor](https://github.com/githubnext/agentics/blob/main/workflows/ci-doctor.md)
sample. See [docs/design.md](docs/design.md) for the design and the reasoning behind it, and [TODO.md](TODO.md) for
remaining and planned work.

> **Status**
> - **Triage:** staged. It previews issues, comments, labels, and agent assignments in the run summary and writes
>   nothing.
> - **Fixes:** the manual path is live: adding `ready-for-fix` to an issue assigns the Copilot coding agent.
>   Automatic fixes start when triage goes live.
> - **Upstream verification:** deployed in the fork, in dry-run mode until `SIGWIN_UPSTREAM_TOKEN` is set.

## How it works

| Step | Trigger | What happens |
|---|---|---|
| Triage ([`sigwin-ci-triage.md`](.github/workflows/sigwin-ci-triage.md)) | Daily at 15:07 UTC (7:07 AM PST, 8:07 AM PDT), or manual. GitHub often starts scheduled runs hours late. | A deterministic collector step gathers evidence for each tab whose latest finished build failed (see [Evidence collector](#evidence-collector)). Copilot starts from that evidence, digs deeper into Prow/GCS artifacts and Kubernetes source when needed, and opens one `sigwin-ci` issue per new root cause or comments on an existing one. It labels each issue `fix-candidate`, `infra-flake`, or `needs-human`. |
| Automatic fix | Same triage run | For up to 3 high-confidence `fix-candidate` issues per run, assigns the Copilot coding agent, which opens a draft PR in the fork of the owning repository: `zylxjtu/kubernetes`, `windows-testing`, `test-infra`, or `cluster-api-provider-azure`. See [Automatic fixes](#automatic-fixes). |
| Manual fix ([`sigwin-ci-fix.md`](.github/workflows/sigwin-ci-fix.md)) | You add `ready-for-fix` | For any other issue you want fixed, for example a reviewed `needs-human` issue or one you filed yourself: assigns the coding agent the same way. |
| Upstream verification ([`prow_verify.py`](.github/scripts/prow_verify.py)) | Started by the triage or fix workflow just before it assigns Copilot, or manual; then keeps watching | For `zylxjtu/kubernetes` fixes: runs the matching SIG Windows Prow presubmits through one quiet upstream draft PR. A round passes only when every job is green; failures go back to Copilot, up to 5 rounds. See [Upstream verification](#upstream-verification). |
| Submit | You | Review the verified change, rewrite the commit message, and mark the upstream draft ready for review. See the [example](#example-one-failure-end-to-end). |

Investigation guidance shared by the workflows lives in
[`.github/runbooks/sigwin-ci.md`](.github/runbooks/sigwin-ci.md).

## Architecture

```mermaid
flowchart LR
  TG["TestGrid + Prow/GCS"]
  subgraph T["zylxjtu/sigwindows-ci-triage"]
    TR["Triage workflow<br/>collector + Copilot agent"]
    IS[("sigwin-ci issues")]
    PV["prow_verify.py"]
  end
  subgraph F["zylxjtu/kubernetes (fork)"]
    CA["Copilot coding agent"]
    P1["PR 1: copilot/fix<br/>into sigwin-ci-base"]
    VB["sigwin-verify/pr-N<br/>one squashed commit"]
    W["sigwin-prow-verify.yml<br/>on copilot-setup"]
  end
  subgraph U["kubernetes/kubernetes"]
    P2["PR 2: draft, on hold,<br/>no reviewers"]
    PR["Prow Windows presubmits"]
  end
  TG --> TR --> IS
  TR -- "starts before assigning" --> W
  IS -- "fix-candidate or ready-for-fix" --> CA --> P1
  W -- "runs" --> PV
  P1 -- "code" --> PV --> VB --> P2
  PV -- "/test" --> P2 --> PR
  PR -- "statuses and JUnit" --> PV
  PV -- "@copilot failures" --> CA
  PV -- "prow-verified" --> P1
```

**Repositories and branches**

| Where | Role | Written by |
|---|---|---|
| `zylxjtu/sigwindows-ci-triage` | Workflows, scripts, tests, issues, and triage state (`memory/sigwin-ci-triage` branch) | You; the triage and fix workflows |
| `zylxjtu/kubernetes` `copilot-setup` (default branch) | Upstream plus two workflow files: `copilot-setup-steps.yml`, which Copilot reads from the default branch, and `sigwin-prow-verify.yml`, which runs `prow_verify.py`. Versioned in [`fork/`](fork/). | You |
| `zylxjtu/kubernetes` `sigwin-ci-base` | Upstream `master`'s tip, fast-forwarded before each assignment. Every fix starts from it. Never commit to it. | `sync_fork_bases.py` |
| `zylxjtu/kubernetes` `copilot/…` | Copilot's work for one issue, and PR 1 | Copilot |
| `zylxjtu/kubernetes` `sigwin-verify/pr-N` | One squashed commit with PR N's code: the head of PR 2 | `prow_verify.py` |
| `zylxjtu/kubernetes` `master` | Identical to upstream; not used by the automation | GitHub's "Sync fork" |
| `kubernetes/kubernetes` | PR 2, where Prow runs the presubmits | `prow_verify.py`, as you |
| Other forks (`windows-testing`, `test-infra`, `cluster-api-provider-azure`) | `sigwin-ci-base` and Copilot PRs; no upstream verification yet | Same as above |

**Two pull requests per fix**

| | PR 1: Copilot's fix | PR 2: verification draft |
|---|---|---|
| Repository | `zylxjtu/kubernetes` | `kubernetes/kubernetes` |
| From → into | `copilot/<fix>` → `sigwin-ci-base` | `zylxjtu:sigwin-verify/pr-N` → `master` |
| Title | Copilot's title with `[fork] ` in front | Copilot's title |
| Commits | Copilot's: "Initial plan" plus one or more per round | One squashed commit, authored by you, with a placeholder message |
| Purpose | Where Copilot works and receives `@copilot` feedback | Runs Prow, which only tests upstream PRs; becomes the PR you submit |

PR 2 is the upstream PR you would open anyway, opened early as a draft so the Windows CI result arrives before you
spend time on it. It uses its own branch so upstream sees one clean commit, updated only after Copilot has finished.

## Evidence collector

[`.github/scripts/collect_sigwin_failures.py`](.github/scripts/collect_sigwin_failures.py) runs before
the agent, outside its firewall, using only the Python standard library. It takes about 10 seconds for
the whole dashboard. For each tab it:

1. Resolves the tab's GCS job path and looks only at the latest finished build. It selects that
   build if it failed and repo memory (`last_triaged.json`) doesn't show it as already triaged. If
   the latest finished build passed, the tab is skipped, even if older builds failed. Running builds
   are skipped. A build counts as finished only once its `finished.json` exists in GCS; a failed
   column without one is treated as running (`running_builds`), so the next older build counts as
   the latest finished one, and the running build is picked up on a later run. The last 10 builds
   are used only for context: the `recent` pattern and each test's recurrence count.
2. Reads the build result and tested revision, and lists artifact directories.
3. Finds JUnit files with a server-side GCS glob and extracts failed cases with their source location,
   owning SIG and feature, a short excerpt, the full text, and how often each test failed recently.
   For each failure it also links up to 3 cited Kubernetes source lines at the tested commit, checking
   that each file exists. The commit comes from the revision in `finished.json` (`v1.35.11-7+d06ebb6f157f94`),
   or from the `gitCommit=` flag in unit-test build logs. The commits of the other repositories the job
   checked out come from `clone-records.json`.
4. Reads the last 256 KB of `build-log.txt` for the Ginkgo summary, error windows, and Prow job
   timeouts.
5. Classifies the build as `test_failures`, `setup_failure`, `job_timeout`, `no_junit`, or
   `infra_failure`.

It then groups failures across tabs by a normalized error signature, matches signatures to open
`sigwin-ci` issues (via `sigwin-sig:` tokens in issue bodies and comments), and lists open
`kubernetes/kubernetes` `sig/windows` failing-test and flake issues. Results go to
`/tmp/gh-aw/agent/sigwin/`.

It also writes a status table to the run's step summary. Each row is a tab's latest finished build, with passing
tabs first, then failing ones, each ordered by priority. Columns:

| Column | Meaning |
|---|---|
| Result | ✅ passed or ❌ failed. ⚪ means no finished build was found or it could not be determined. |
| Passed / Failed / Total | JUnit test cases in that build. Total is passed plus failed; skipped tests are excluded. — means the build produced no JUnit, for example after a Prow job timeout. |
| Outcome | For a new failure: `test_failures`, `setup_failure`, `job_timeout`, `no_junit`, or `infra_failure`. *triaged earlier* means a previous run already handled this build. |
| Errors | Transient fetch failures: network errors, timeouts, or HTTP 5xx after 3 retries. A new failure with errors is not marked triaged, so it is retried next run. |
| Missing | Evidence that doesn't exist or can't be read: HTTP 404, a file over the size cap, or invalid JSON or XML. It is not retried. |

Collector state only advances for builds collected without transient errors (network or server
failures), so those are retried next run. Permanent gaps such as missing files or more failed cases
than the cap are recorded under `missing` and `truncated_failures`, and don't block state. A malformed
state file is ignored rather than failing the run.

Triage state lives in gh-aw repo memory, on the `memory/sigwin-ci-triage` branch:

| File | Written by | Contents |
|---|---|---|
| `last_triaged.json` | Collector | Tab to last triaged build ID |
| `pending_state.json` | Collector | The state this run proposes, with a per-run token |
| `reported_tabs.json` | Agent | The tabs it reported in this run, with the same token |

At the start of each run, the collector marks as triaged only the tabs the previous run's agent listed,
and only when the tokens match. Deferred tabs, and every tab of a run whose agent wrote no list, are
picked up again. The agent never edits the state itself.

Several pieces come from [k8s_test_analyzer](https://github.com/zylxjtu/k8s_test_analyzer):

- **Job path lookup:** the order from its `TestGridClient.get_prowjob_name`: the table's `query`, then
  a `{job}.Overall` row in the table, then in the summary. Each tab file records the source used in
  `job_source`. Both lookups agree on all 17 current tabs. The analyzer's regex fallback is left out
  because it maps `windows-unit-master` and `windows-e2e-node-master` to paths that don't exist.
- **SIG and feature tags:** from its JUnit test-name parsing.
- **XML cleanup:** its JUnit sanitizing.
- **Runbook guidance:** the failure, regression, and flake patterns in its debugging guides.

Run it locally:

```bash
python3 .github/scripts/collect_sigwin_failures.py --out /tmp/sigwin --memory-dir "$(mktemp -d)"
python3 -m unittest discover -s tests
```

### Priorities

[`.github/sigwin-priorities.json`](.github/sigwin-priorities.json) lists the priority-1 tabs. Today
these are `capz-windows-master`, `capz-windows-master-2025`, `windows-e2e-node-master`, and
`windows-unit-master`. Every other tab is priority 2.

- The collector tags each tab and failure group with its priority. A group spanning both priorities
  is priority 1. Priority-1 groups come first in the manifest and the run summary.
- The agent handles all priority-1 root causes before any priority-2 ones. Priority 2 only gets the
  issue slots left over in that run (5 per run). Priority-2 failures it doesn't reach are picked up
  in later runs.
- Edit the file and commit; no recompile is needed. A listed tab that is not on the dashboard,
  for example after a rename, is reported in the manifest's `errors`.

## Automatic fixes

A `fix-candidate` label means a product bug, test bug, or CI/job config problem diagnosed at **high** confidence in a
supported repository, confirmed by reading the cited source. In the same run, the triage agent assigns such an issue
to the Copilot coding agent, which works for up to 59 minutes and opens a draft PR in the matching fork:

- **Gate:** gh-aw assigns only issues that carry both `sigwin-ci` and `fix-candidate` at assignment time, at most 3
  per run, and only to the four forks. An issue already assigned to Copilot is never assigned again.
- **Fresh base:** before the agent runs, [`sync_fork_bases.py`](.github/scripts/sync_fork_bases.py) points a
  `sigwin-ci-base` branch in each fork at the tip of upstream's default branch, fast-forward only. The coding agent
  branches from it (one `copilot/…` branch per issue) and targets its draft PR at it, so fixes start from current
  upstream code while the forks' default branches stay untouched. The sync is skipped while the workflow is staged.
- **Instructions:** the fix rules are in the workflow's `custom-instructions`: the smallest change the evidence
  supports, no new skips or weakened assertions to hide a failure (existing skips stay unless the fix requires
  changing them), unit tests and `gofmt`, and a PR description with evidence, checks run,
  and a note that verification on Windows in Prow is still required. The coding agent runs on Linux, so for
  Windows-specific failures it also cross-checks with `GOOS=windows go vet` and must not claim the failing test
  passes.
- **Off switch:** without the `GH_AW_AGENT_TOKEN` secret, no fork is synced and nothing is assigned; triage still
  files issues.

For fixes in `zylxjtu/kubernetes`, [upstream verification](#upstream-verification) takes over: the workflow that
assigns Copilot has already started a watcher, which waits for Copilot's PR.

## Upstream verification

The coding agent runs on Linux, so it can't run the Windows jobs that failed. The verification logic lives in this
repository; the fork has only a thin wrapper workflow,
[`sigwin-prow-verify.yml`](fork/.github/workflows/sigwin-prow-verify.yml), which checks out this repository and runs
[`prow_verify.py`](.github/scripts/prow_verify.py). It runs in the fork so the upstream token can live in an
environment that only the fork's `copilot-setup` branch may use.

**When it runs.** The triage and fix workflows start it with
[`start_verify_watcher.py`](.github/scripts/start_verify_watcher.py) just before they assign Copilot (skipped while
staged), using `GH_AW_AGENT_TOKEN`, so the run counts as yours. It can't start when Copilot's session ends instead:
GitHub holds every run that Copilot triggers until a human approves it, and its approval API works only for PRs
from forks. The watcher waits up to 30 minutes (90 after triage, whose agent runs longer) for Copilot's PR to
appear, then follows it. You can also run it by hand, for example after an `@copilot` comment of your own. Only one
watcher runs at a time; another waits until it finishes, and each check covers every open Copilot PR.

For each open Copilot PR in `zylxjtu/kubernetes` that targets `sigwin-ci-base`:

0. **Guard.** If the PR changes anything other than Go source, or Go files under `.github/`, `build/`, `cluster/`,
   `hack/`, `third_party/`, or `vendor/`, it goes to a human (`needs-human`) instead of upstream. Those files could
   run arbitrary code in CI, and posting `/test` as an org member vouches for the change. To verify such a PR anyway,
   review the diff, add the `verify-any-files` label yourself (the label counts only when the fork owner adds it),
   and run the workflow by hand for that PR with `reset`.
1. **Squash.** It commits the PR's tree as one commit on its merge base with `sigwin-ci-base` and force-pushes it to
   `sigwin-verify/pr-N`. The message is a fixed placeholder, and the commit has no Copilot co-author trailer:
   Kubernetes' [AI guidance](https://github.com/kubernetes/community/blob/master/contributors/guide/contributing.md#ai-guidance)
   allows neither AI co-authors nor AI-written commit messages.
2. **Draft.** It opens one draft PR from that branch in `kubernetes/kubernetes`, or reuses it in later rounds. The
   draft takes the fork PR's title as Copilot wrote it, and the fork PR gets `[fork] ` in front; both are set again
   each round, because Copilot may retitle its PR. The description has `/hold`, `/uncc` (Prow's reviewer assignment skips descriptions with `/cc` or `/uncc`, so no
   reviewer is pinged), `/kind failing-test`, `/sig windows`, links to the TestGrid tabs, the fork PR, and the issue,
   and the AI disclosure the guidance requires. Draft PRs get no automatic presubmits in `kubernetes/kubernetes`.
   Prow still adds the SIG and area labels that the OWNERS files of the changed directories list (for example
   `sig/node` and `area/kubelet` for `pkg/kubelet`) on every push, with no exception for drafts, and those labels
   can add the draft to SIG project boards. That's expected: the labels are correct for the final PR.
3. **Test.** It finds the issue through the PR's closing reference (Copilot ends its description with `Fixes` and
   the issue) and comments `/test` for the presubmits that match the TestGrid tabs linked in the issue, such as
   `https://testgrid.k8s.io/sig-windows-signal#windows-unit-master`. Triage issues link every affected tab; an issue
   you file yourself needs at least one such link. The mapping is in
   [`sigwin-presubmits.json`](.github/sigwin-presubmits.json):

   | Tab | Presubmit |
   |---|---|
   | `windows-unit-master` | `pull-kubernetes-unit-windows-master` |
   | `windows-e2e-node-master` | `pull-kubernetes-e2enode-windows` |
   | `capz-windows-master`, `capz-windows-master-2025` | `pull-kubernetes-e2e-capz-windows` (Windows Server 2022; no 2025 presubmit exists) |
   | `capz-windows-master-serial-slow` | `pull-kubernetes-e2e-capz-windows-serial-slow` |

   Tabs without a presubmit, such as Hyper-V, are left to a human.
4. **Judge.** A round **passes only when every requested Prow job is green**. When a job fails, the script reads its
   JUnit results from GCS and compares them, **test by test**, with the latest periodic build of the issue's tabs.
   Unit jobs record one JUnit case per package, so each case is split into its failing tests by their `--- FAIL:`
   lines. Each failing test is:
   - a *target*: the issue's failure (one of its signatures, or the same test);
   - *new*: not failing in the periodic build, so likely caused by the change, including another test in a package
     that already fails;
   - *also failing on `master`*: the same test fails in the periodic build. These count too, because the job must
     be green. The exception is a test that an open upstream PR already fixes: one that names the test in its title
     or description and changes files in the test's own package directory (`test/e2e` for e2e tests). Copilot
     leaves such a test alone, once: if it still fails after that PR closes, it's Copilot's to fix.
5. **Report.**
   - **Pass (all green):** the fork PR gets `prow-verified`, and the issue gets a comment. The upstream draft stays on
     hold for you.
   - **Fail:** an `@copilot` comment on the fork PR lists every failing test in those groups, with excerpts, and the
     tests to leave alone with their upstream PRs. Copilot works on the same branch, and the watcher starts the next
     round when its session ends. There are at most 5 rounds.
   - **Only tests with an open upstream fix still fail:** the PR is `blocked-upstream`. No round is used and no
     feedback is sent. Each later run checks those upstream PRs; once they are all closed, it fast-forwards
     `sigwin-ci-base`, merges it into Copilot's branch, and runs the same round again on the merged code. A merge
     conflict goes to a human.
   - **No test results:** a job that fails without failing tests is re-run once, then handed to a human. Results
     that can't be read (GCS or TestGrid errors) are retried for 2 hours before anyone is told.
   - **Round 5 fails, or Copilot stops changing the code:** the fork PR gets `needs-human`, and the upstream draft
     stays open.

   On a pass, a block, or a handover, `github-actions[bot]` also comments on the fork PR and mentions you.
   Everything else is posted with your token, and GitHub never notifies you about your own comments.

**How each side learns about the other.** Nothing is pushed to the script; it checks. The watcher is already running
when Copilot finishes. It compares the fork PR's head with the one in its marker to spot new code, and reads
Prow's results as commit statuses on the draft's commit. Events in `kubernetes/kubernetes` can't start workflows in
the fork, and GitHub delays frequent schedules on quiet repositories by hours (the 20-minute schedule fired once in
16 hours). So the run **watches**: while any PR waits on Copilot or Prow, it checks again every 5 minutes, for up to
5.5 hours, then starts a fresh run to continue, at most 3 times. A finished presubmit is noticed within about 5
minutes. Copilot learns of failures through the `@copilot` comment.

The state of each PR is a hidden marker in the last status comment on the fork PR, written as the fork owner. At most
3 verification drafts are open upstream at once. Without the `SIGWIN_UPSTREAM_TOKEN` secret the workflow only reads
and logs what it would write. A `blocked-upstream` PR is re-checked by every later run, such as the next triage run's
watcher. After `needs-human` or a closed draft, verification stops for that PR until you run it by hand with
`reset` (see [Operating](#operating)). To submit a verified fix, follow step 6 of the
[example](#example-one-failure-end-to-end).

## Example: one failure, end to end

This follows a real failure. Steps 2 to 5 ran live on Dec 7 with hand-filed issue #2: Copilot's fork PR
zylxjtu/kubernetes#2 and the upstream draft kubernetes/kubernetes#144755. That run used the earlier pass rule; step 5
shows what the current rule does with the same result.

1. **Triage files the issue.** The daily run finds that the latest `windows-unit-master` build failed 7 tests. The agent
   reads the cited source and files `[sigwin-ci] Infeasible-resize metric test ignores Windows resize rejection
   (windows-unit-master)`. The issue has the TestGrid link, the Prow build, quoted source lines with permalinks, a
   proposed fix, and `Signatures: sigwin-sig:a3a1ddc44544`. Its label is `fix-candidate` (high confidence), and the
   same run assigns Copilot.
   *By hand instead:* file an issue like that yourself, with at least the TestGrid link, and add `ready-for-fix`.
2. **Copilot writes the fix.** `sigwin-ci-base` is fast-forwarded to upstream's tip. Copilot opens **PR 1**,
   `copilot/sigwin-ci-infeasible-resize-metric-test-fix` → `sigwin-ci-base`, titled `[WIP] …` while it works. It edits
   `pkg/kubelet/allocation/allocation_manager_test.go`, runs the Linux test and `GOOS=windows go vet`, and ends the
   description with a `Fixes` reference to the issue.
3. **Round 1 starts.** The fix workflow started the watcher just before assigning Copilot. It waited while Copilot
   worked, and when the session ended:
   - The guard passes: only a Go test file changed.
   - The PR's code becomes one commit on `sigwin-verify/pr-1`.
   - **PR 2** opens in `kubernetes/kubernetes` with PR 1's title, `Fix Windows infeasible resize metric expectation`:
     a draft with `/hold` and `/uncc`, and no reviewers. PR 1 becomes
     `[fork] Fix Windows infeasible resize metric expectation`.
   - It comments `/test pull-kubernetes-unit-windows-master` there.
   - PR 1 gets a comment: "🔄 Round 1 of 5: testing this PR as one commit on the upstream draft …".
4. **Prow runs the job.** The presubmit creates a Windows Server 2022 VM in Azure and runs the full unit suite, about
   35 minutes, then reports ✅ or ❌ on PR 2's commit. The watching wrapper reads the result within about 5 minutes.
5. **The script judges the result.** On Dec 7 the target test passed on Windows, but the job stayed ❌ because 4
   other Windows unit tests also fail on `master`. Under the current rule that round fails:
   - All four (`TestGenerateAPIPodStatusSwapEnforcement` in `pkg/kubelet`, and tests in `kuberuntime`,
     `volumemanager/cache`, and `controlplane/apiserver`) are listed under **Also failing on `master`**, and PR 1
     gets `@copilot … Every requested job must pass …` with their excerpts. The swap test is named in upstream
     #142372, but that PR only changes `pkg/kubelet/userns`, so it doesn't count as a fix.
   - Copilot fixes them on the same branch, and round 2 force-pushes `sigwin-verify/pr-1` and runs `/test` again on
     the same PR 2.
   - Had an open upstream PR changed `pkg/kubelet` to fix the swap test, Copilot would have been told to leave it,
     and if only that test still failed, PR 1 would wait in `blocked-upstream` until that PR closed, then run the
     round again on the merged `sigwin-ci-base`.
   - When every requested job is green, PR 1 gets `prow-verified`, the issue gets a comment, and
     `github-actions[bot]` comments `@zylxjtu ✅ Verification passed …`, which notifies you.
6. **You submit PR 2.**
   1. Close PR 1, so the automation leaves `sigwin-verify/pr-1` alone.
   2. Review PR 2's diff. Kubernetes expects you to understand and be able to explain every line.
   3. Rewrite the placeholder commit message:

      ```bash
      git fetch https://github.com/zylxjtu/kubernetes sigwin-verify/pr-1
      git checkout -b fix-allocation-metric FETCH_HEAD
      git commit --amend        # your own message; no AI co-author trailer
      git push --force https://github.com/zylxjtu/kubernetes HEAD:sigwin-verify/pr-1
      ```

   4. Edit PR 2: check the title, fill in the PR template, remove the `/uncc` line from the description, and keep
      the AI disclosure.
   5. Comment `/hold cancel`, then mark PR 2 ready for review. Prow requests two reviewers then and starts the
      always-run presubmits. The Windows job's result stays on the old commit, so comment
      `/test pull-kubernetes-unit-windows-master` again to show it on the final one.
   6. After it merges and the tab is green, close the issue.

If verification gives up (`needs-human`), the comments on PR 1 say why. Fix the PR yourself or with `@copilot`, then
restart it by hand with `reset`.

## Setup

1. Create the secrets. All three are personal access tokens owned by your account.

   | Secret | Stored in | Used by | Token |
   |---|---|---|---|
   | `COPILOT_GITHUB_TOKEN` | This repo, Actions secret | Triage and fix workflows (model access) | Fine-grained. Account permission **Copilot Requests: Read**. [Prefilled form](https://github.com/settings/personal-access-tokens/new?name=COPILOT_GITHUB_TOKEN&description=GitHub+Agentic+Workflows+-+Copilot+engine+authentication&user_copilot_requests=read). |
   | `GH_AW_AGENT_TOKEN` | This repo, Actions secret | Triage and fix workflows (coding agent assignment and the `sigwin-ci-base` sync) | Fine-grained, for this repo and the four forks. Metadata **read**. Actions, contents, issues, pull requests, and workflows **read and write**. Workflows is needed because the sync moves `sigwin-ci-base` onto upstream commits that change `.github/workflows` in some forks. |
   | `SIGWIN_UPSTREAM_TOKEN` | `zylxjtu/kubernetes`, secret of the `sigwin-upstream` environment | Upstream verification (draft PRs and `/test` upstream; status comments and labels in the fork) | **Classic**, `public_repo` scope only. Fine-grained tokens can't open PRs or comment in repositories you don't own. |

   Each command prompts for the token without echoing it:

   ```bash
   gh secret set COPILOT_GITHUB_TOKEN --repo zylxjtu/sigwindows-ci-triage
   gh secret set GH_AW_AGENT_TOKEN --repo zylxjtu/sigwindows-ci-triage
   gh secret set SIGWIN_UPSTREAM_TOKEN --env sigwin-upstream --repo zylxjtu/kubernetes
   ```

   `SIGWIN_UPSTREAM_TOKEN` acts as you on every public repository, so it lives in the fork's `sigwin-upstream`
   environment, which only the `copilot-setup` branch may use. Workflows that Copilot writes on its branches can't
   read it, even if someone approves their runs. Don't store it as a repository secret, and don't put it in the
   `copilot` environment, whose secrets go to the coding agent.

2. Prepare `zylxjtu/kubernetes`. This is already done; the commands are here to rebuild it.
   - **Default branch `copilot-setup`:** upstream plus the two files in [`fork/`](fork/). The coding agent reads
     `copilot-setup-steps.yml` only from the default branch. It installs the Go version pinned in `sigwin-ci-base`'s
     `.go-version`, because `copilot-setup` isn't kept in sync and `setup-go` sets `GOTOOLCHAIN=local`. Copy changed
     files there as described in [`fork/README.md`](fork/README.md). `master` stays identical to upstream, so
     GitHub's "Sync fork" works on it.
   - **Environment `sigwin-upstream`,** limited to `copilot-setup`:

     ```bash
     echo '{"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}' |
       gh api -X PUT repos/zylxjtu/kubernetes/environments/sigwin-upstream --input -
     gh api -X POST repos/zylxjtu/kubernetes/environments/sigwin-upstream/deployment-branch-policies \
       -f name=copilot-setup -f type=branch
     ```

   The other forks have only `sigwin-ci-base`; they get setup steps when a fix first goes there (see
   [TODO.md](TODO.md)).

## Operating

Triage, from this repository:

```bash
gh aw run sigwin-ci-triage      # Run triage now
gh aw status                    # Workflow state
gh aw logs sigwin-ci-triage     # Download recent run logs
gh aw audit <run-id>            # Detailed report for one run
```

Upstream verification, in the fork:

```bash
V="gh workflow run sigwin-prow-verify.yml -R zylxjtu/kubernetes --ref copilot-setup"
$V                               # Check every open Copilot PR now
$V -f pr=12                      # Check one PR
$V -f pr=12 -f reset=true        # Restart PR 12 at round 1, for example after needs-human
$V -f dry_run=true               # Log what it would do, write nothing
```

Each run's summary lists every Copilot PR and its phase. The details are in the status comments on each PR.

### Rollout

1. **Preview.** Run triage manually a few times. Check the staged previews in each run summary.
2. **Test the fix path by hand.** Done on Dec 4–5. Add `GH_AW_AGENT_TOKEN`, and remove `staged: true` from
   `sigwin-ci-fix.md`. File one issue for a single failure, with its TestGrid link, then add `ready-for-fix`.
   Check that `sigwin-ci-base` was synced and the draft PR targets it.
3. **Turn on upstream verification.** Add `SIGWIN_UPSTREAM_TOKEN` to the fork's `sigwin-upstream` environment.
   Until then the verification workflow runs in dry-run mode; its run summary shows what it would do. Test it with
   one hand-filed issue as in step 2, and check that the draft has one commit, requests no reviewers, and runs only
   the mapped presubmit.
4. **Go live with triage.**
   - Remove `staged: true` from `sigwin-ci-triage.md`, run `gh aw compile`, and commit both files. With
     `GH_AW_AGENT_TOKEN` set, this also turns on automatic fixes for high-confidence `fix-candidate` issues.
   - Delete the `memory/sigwin-ci-triage` branch. Staged runs still update repo memory, so without this
     the failures they already processed would never be filed:
     `gh api -X DELETE repos/zylxjtu/sigwindows-ci-triage/git/refs/heads/memory/sigwin-ci-triage`

### Changing a workflow

Edit the `.md` file, run `gh aw compile`, and commit the `.md` and the regenerated `.lock.yml`
together. Never edit `.lock.yml` files by hand. Changes to the collector script or runbook take
effect without recompiling.

## Labels

Issue labels, in this repository:

| Label | Meaning |
|---|---|
| `sigwin-ci` | Issue created by the triage workflow |
| `fix-candidate` | Product bug, test bug, or CI/job config, at high confidence, in a supported repository, confirmed by reading the cited source. Starts an automatic draft PR. |
| `infra-flake` | Infrastructure or flaky failure; no code fix proposed |
| `needs-human` | Anything else: unknown cause, medium or low confidence, another owning repository, or missing evidence |
| `ready-for-fix` | Added by you to request a draft PR for an issue the automation didn't fix |
| `triage-pinned` | Human-set triage label; the workflow comments but never relabels |

Every triage issue has exactly one of `fix-candidate`, `infra-flake`, or `needs-human`. When a later run's
evidence changes the classification, the agent swaps the label and explains why in a comment. It can only add
or remove those three labels, only on issues labeled `sigwin-ci`, and never on issues labeled `triage-pinned`.
To keep your own classification, set the label you want and add `triage-pinned`.

PR labels, on Copilot's PRs in `zylxjtu/kubernetes`:

| Label | Meaning |
|---|---|
| `prow-verified` | Every requested upstream presubmit passed (all green) on the PR's current code. Removed when a new round starts. |
| `needs-human` | Verification stopped: the PR changes files other than Go source, 5 rounds failed, a job failed twice without test results, results stayed unreadable, or Copilot stopped changing the code. The PR's comments say which. |
| `verify-any-files` | Added by you after reviewing the diff, to let verification run on a PR that changes files other than Go source. Ignored when anyone else adds it. |

## Guardrails

- The triage agent job is read-only. Network access is limited to GitHub, TestGrid, GCS, and Prow.
  All writes go through gh-aw safe outputs, which are capped per run.
- Logs and artifacts are treated as untrusted input.
- Failures are not fixed by skipping or weakening tests. Infra and flaky failures get labels, not
  PRs.
- Draft PRs are opened automatically only for high-confidence `fix-candidate` issues, at most 3 per run, and only
  in your forks. Upstream, automation opens only draft PRs on hold that request no reviewers, at most 3 at a time,
  and posts only `/test` there. A human rewrites the commit message and marks every upstream PR ready. Nothing is
  merged automatically.
- Code Copilot writes is never run by our workflows. `prow_verify.py` reads it through the API and copies it into
  one commit; Prow runs it, on Kubernetes infrastructure, without our tokens. PRs that change anything other than Go
  source go to a human before any `/test`.
- `SIGWIN_UPSTREAM_TOKEN` is usable only from the fork's `copilot-setup` branch, which Copilot can't push to. Still,
  don't approve workflow runs on Copilot's PRs without reading the diff.
- Linux checks on GitHub runners don't verify Windows behavior. The Windows Prow presubmits do, through the
  upstream verification drafts.
