# sigwindows-ci-triage

Watches the [sig-windows-signal](https://testgrid.k8s.io/sig-windows-signal) TestGrid dashboard and files one issue
per new root cause. When a fix is clear, the Copilot coding agent writes it in a fork. The fix is then checked with
the real SIG Windows Prow presubmits through a quiet draft PR upstream, and failures go back to Copilot until the
checks pass or a human takes over. You review and submit the result.

The triage and fix workflows run with
[GitHub Agentic Workflows (gh-aw)](https://github.com/github/gh-aw). Their investigation prompt
is adapted from the [CI Doctor](https://github.com/githubnext/agentics/blob/main/workflows/ci-doctor.md)
sample. See [docs/design.md](docs/design.md) for the design and the reasoning behind it,
[docs/why_gh_aw.md](docs/why_gh_aw.md) for why it runs on gh-aw, and [TODO.md](TODO.md) for
remaining and planned work.

> **Status**
> - **Triage:** live since Dec 7. Each run files up to 5 issues and comments on tracked ones.
> - **Fixes:** live. Triage assigns the Copilot coding agent to up to 5 high-confidence `fix-candidate` issues per
>   run, and adding `ready-for-fix` to an issue assigns it by hand.
> - **Upstream verification:** live in the fork, with Copilot code review before each Prow round.

## How it works

| Step | Trigger | What happens |
|---|---|---|
| Triage ([`sigwin-ci-triage.md`](.github/workflows/sigwin-ci-triage.md)) | `workflow_dispatch` only, from an external scheduler or by hand. There is no GitHub schedule: it started runs 10–15 hours late. | A deterministic collector step gathers evidence for each tab whose latest finished build failed (see [Evidence collector](#evidence-collector)). Copilot starts from that evidence, digs deeper into Prow/GCS artifacts and Kubernetes source when needed, and opens one `sigwin-ci` issue per new root cause or comments on an existing one. It labels each issue `fix-candidate`, `infra-flake`, or `needs-human`. |
| Automatic fix | Same triage run | For up to 5 high-confidence `fix-candidate` issues per run, assigns the Copilot coding agent, which opens a draft PR in the fork of the owning repository: `zylxjtu/kubernetes`, `windows-testing`, `test-infra`, or `cluster-api-provider-azure`. See [Automatic fixes](#automatic-fixes). |
| Manual fix ([`sigwin-ci-fix.md`](.github/workflows/sigwin-ci-fix.md)) | You add `ready-for-fix` | For any other issue you want fixed, for example a reviewed `needs-human` issue or one you filed yourself: assigns the coding agent the same way. |
| Upstream verification ([`prow_verify.py`](.github/scripts/prow_verify.py)) | Started by the triage or fix workflow just before it assigns Copilot, or manual; then keeps watching | For `zylxjtu/kubernetes` fixes: has Copilot code review check each new version, then runs the matching SIG Windows Prow presubmits through one quiet upstream draft PR. A round passes when the issue's failures are fixed and nothing new fails; remaining failures go back to Copilot, up to 3 rounds. See [Upstream verification](#upstream-verification). |
| Status ([`sigwin_status.py`](.github/scripts/sigwin_status.py)) | After each triage or fix run, after each verification pass that changed something, every 6 hours, or manual | Rewrites one pinned issue, **SIG Windows CI status**, with everything below in one page. See [Operating](#operating). |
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
    CA["Copilot coding agent<br/>claude-sonnet-5.5"]
    CR["Copilot code review<br/>Balanced: GPT models"]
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
  PV -- "requests review" --> CR -- "comments" --> P1
  PV -- "review comments and failures<br/>(agent task)" --> CA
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
| Commits | Copilot's: "Initial plan" plus one or more per round | One squashed commit, authored by you, with a template message built from facts |
| Purpose | Where Copilot works, Copilot code review comments, and verification reports | Runs Prow, which only tests upstream PRs; becomes the PR you submit |

PR 2 is the upstream PR you would open anyway, opened early as a draft so the Windows CI result arrives before you
spend time on it. It uses its own branch so upstream sees one clean commit, updated only after Copilot has finished.
Copilot can't open its PR upstream itself, and a single upstream PR from Copilot's branch would break the AI guidance
and send every Copilot push upstream; see
[Two pull requests per fix](docs/design.md#two-pull-requests-per-fix) for the reasoning.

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

It then groups failures across tabs by a normalized error signature and matches each group to `sigwin-ci`
issues, open ones and those closed in the last 180 days, through the tokens on their `Signatures:` line (in bodies
and comments): `sigwin-sig:` for the error signature, and `sigwin-test:` for each failing test
(`pkg/kubelet/allocation.TestX` for a unit test, a hash of the name for others). The test tokens still match when
the error text, and with it the signature, changes. It also lists open `kubernetes/kubernetes` `sig/windows`
failing-test and flake issues.

What triage does with a failure, by its best match:

| Match | Triage |
|---|---|
| An open issue | Comments on it with the new build and evidence; no new issue |
| An issue closed as not planned or duplicate | Nothing: a human decided |
| An issue closed as completed in the last 30 days | Reopens it with a `Regressed:` comment. If Copilot is still assigned from the first fix, it's removed, so a `fix-candidate` gets a new Copilot fix in the same run |
| An issue closed as completed earlier | New issue starting "Regression of #N" |
| Nothing | New issue |

It also looks for open `kubernetes/kubernetes` PRs that already fix each failure: PRs whose title or description
names the failing Go test and that change files in its package (for an e2e test, the longest plain part of its name,
and files under `test/e2e`). Naming the test isn't enough: #142372 lists the failing swap test but only changes
`pkg/kubelet/userns`. Our own verification drafts are skipped. Such a failure is labeled `upstream-fix`, its issue
links the PRs, and it never gets a Copilot fix. If the PR closes or merges while the test still fails, the next run
investigates it again. A PR that fixes a failure without naming the test is missed. Results go to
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

- **Gate:** gh-aw assigns only issues that carry both `sigwin-ci` and `fix-candidate` at assignment time, at most 5
  per run, and only to the four forks. An issue already assigned to Copilot is never assigned again, except a
  regression that triage reopened and removed Copilot from.
- **Fresh base:** before the agent runs, [`sync_fork_bases.py`](.github/scripts/sync_fork_bases.py) points a
  `sigwin-ci-base` branch in each fork at the tip of upstream's default branch, fast-forward only. The coding agent
  branches from it (one `copilot/…` branch per issue) and targets its draft PR at it, so fixes start from current
  upstream code while the forks' default branches stay untouched. The sync is skipped while the workflow is staged.
- **Instructions:** the fix rules are in the workflow's `custom-instructions`: the smallest change the evidence
  supports, no new skips or weakened assertions to hide a failure (existing skips stay unless the fix requires
  changing them; the one allowed new skip is a Windows-only skip of a test that exercises a Linux-only mechanism,
  when the issue proposes it and cites an existing skip for the same mechanism), unit tests and `gofmt`, and a PR description with evidence, checks run,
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
1. **Review.** Before each Prow round, up to 3 times per PR, it requests a Copilot code review of the new code on the
   fork PR, at the Balanced effort. The fix is written by `claude-sonnet-5.5`, and Balanced reviews with GPT models
   only, so Copilot never reviews its own model's work. The review's verdict line ("Needs a closer look") is ignored,
   because the reviewer can't see Windows CI yet; its inline comments decide:
   - **No comments:** the round goes to Prow.
   - **Comments:** they go back to Copilot as an agent task on the PR's branch (see *Feedback* below). New code is
     reviewed again; if Copilot only replies, the code goes to Prow as it is, and the pass comment lists those review
     comments for you.
   - **No review:** if the request is refused or no review arrives within 30 minutes, the round goes to Prow and the
     pass comment says so.
2. **Squash.** It commits the PR's tree as one commit on its merge base with `sigwin-ci-base` and force-pushes it to
   `sigwin-verify/pr-N`. The commit has no Copilot co-author trailer, and its message isn't Copilot's:
   Kubernetes' [AI guidance](https://github.com/kubernetes/community/blob/master/contributors/guide/contributing.md#ai-guidance)
   allows neither AI co-authors nor AI-written commit messages. The script fills a fixed template with facts
   instead: the issue's failing tests (matched by signature in the latest periodic build), the changed files with
   their line counts, the TestGrid tabs, and the fork PR. For PR #2 the subject would be
   `Fix TestRetryPendingAllocationsInfeasibleMetric on Windows`. When the test names can't be read, or don't fit
   in 72 characters, the subject names the changed package instead.
3. **Draft.** It opens one draft PR from that branch in `kubernetes/kubernetes`, or reuses it in later rounds. The
   draft takes the fork PR's title as Copilot wrote it, and the fork PR gets `[fork] ` in front; both are set again
   each round, because Copilot may retitle its PR. The description has `/hold`, `/uncc` (Prow's reviewer assignment skips descriptions with `/cc` or `/uncc`, so no
   reviewer is pinged), `/kind failing-test`, `/sig windows`, links to the TestGrid tabs, the fork PR, and the issue,
   and the AI disclosure the guidance requires. Draft PRs get no automatic presubmits in `kubernetes/kubernetes`.
   Prow still adds the SIG and area labels that the OWNERS files of the changed directories list (for example
   `sig/node` and `area/kubelet` for `pkg/kubelet`) on every push, with no exception for drafts, and those labels
   can add the draft to SIG project boards. That's expected: the labels are correct for the final PR.
4. **Test.** It finds the issue through the PR's closing reference (Copilot ends its description with `Fixes` and
   the issue) and comments `/test` for the presubmits that match the TestGrid tabs linked in the issue, such as
   `https://testgrid.k8s.io/sig-windows-signal#windows-unit-master`. Triage issues link every affected tab; an issue
   you file yourself needs at least one such link. The mapping is in
   [`sigwin-presubmits.json`](.github/sigwin-presubmits.json):

   | Tab | Presubmit |
   |---|---|
   | `windows-unit-master` | `pull-kubernetes-unit-windows-master` |
   | `windows-e2e-node-master` | `pull-kubernetes-e2enode-windows` |
   | `capz-windows-master` | `pull-kubernetes-e2e-capz-windows` (Windows Server 2022) |
   | `capz-windows-master-serial-slow` | `pull-kubernetes-e2e-capz-windows-serial-slow` |

   Tabs without a presubmit are left to a human. That includes Hyper-V and `capz-windows-master-2025`: no
   `kubernetes/kubernetes` presubmit runs Windows Server 2025, and the 2022 job can pass a 2025-only failure without
   testing it. An issue that fails on both 2022 and 2025 is verified on 2022, and the fork PR says that 2025 isn't
   covered. Once a `pull-kubernetes-e2e-capz-windows-2025` presubmit exists upstream, map the 2025 tab to it.
5. **Judge.** When the jobs finish, it reads their JUnit results from GCS and compares them, **test by test**, with
   the latest periodic build of the issue's tabs. Unit jobs record one JUnit case per package, so each case is split
   into its failing tests by their `--- FAIL:` lines. A failing test is a *target* when it is the issue's failure
   (one of its signatures, or the same test), *pre-existing* when the same test also fails in the periodic build,
   and *new* otherwise, including another test in a package that already fails, or a package that fails without
   naming a test, such as a panic or build failure. The round passes when no target or new failure remains and
   every target **ran and passed**: absence from the failures isn't enough, because a presubmit can focus or skip
   tests differently from the periodic job (the serial-slow presubmit skips a graceful-shutdown test that the
   periodic job runs). A target ran if its JUnit case passed, or, for a unit test in a package that failed because
   of another test, if the package output shows `--- PASS` or `--- SKIP` for it. Otherwise the PR goes to a human
   with the tests that didn't run. So does a PR whose issue no longer fails in the latest periodic build.
   Pre-existing failures belong to their own issues and fixes, so a job can pass verification while Prow still
   shows ❌; the pass comment then says so and names those tests. Because each PR is judged only on its own
   failures, fixes for different failures in the same job are verified in parallel without waiting on each other.
6. **Report.**
   - **Pass:** the fork PR gets `prow-verified`, and the issue gets a comment. The upstream draft stays on hold for you.
     Review comments that Copilot answered without a code change are listed in the pass comment.
   - **Fail:** the target and new failures, with excerpts, go back to Copilot (see *Feedback*), and the pre-existing
     ones are named as probably unrelated. The same text is posted on the fork PR. Copilot works on the same branch;
     its new code is reviewed (while reviews remain) and then starts the next round.
   - **No test results:** a job that fails without failing tests is re-run once, then handed to a human. Results
     that can't be read (GCS or TestGrid errors) are retried for 2 hours before anyone is told.
   - **Round 3 fails, or Copilot stops changing the code:** the fork PR gets `needs-human`, and the upstream draft
     stays open.

   On a pass or a handover, `github-actions[bot]` also comments on the fork PR and mentions you.
   Everything else is posted with your token, and GitHub never notifies you about your own comments.

**How each side learns about the other.** Nothing is pushed to the script; it checks. The watcher is already running
when Copilot finishes. It compares the fork PR's head with the one in its marker to spot new code, and reads
Prow's results as commit statuses on the draft's commit. Events in `kubernetes/kubernetes` can't start workflows in
the fork, and GitHub delays frequent schedules on quiet repositories by hours (the 20-minute schedule fired once in
16 hours). So the run **watches**: while any PR waits on Copilot or Prow, it checks again every 5 minutes, for up to
5.5 hours, then starts a fresh run to continue, at most 3 times. A finished presubmit is noticed within about 5
minutes.

**Feedback.** Review comments and Prow failures reach Copilot as an
[agent task](https://docs.github.com/en/rest/agent-tasks/agent-tasks) on the PR's branch (`head_ref` and
`base_ref`), which runs a follow-up session on the same PR with `claude-sonnet-5.5`. An `@copilot` comment posted
through the API would run on the Auto model, which picked a GPT model on PR #2, the same family as the reviewer.
The status comments on the fork PR therefore never mention `@copilot`. If the agent tasks API refuses, the script
falls back to an `@copilot` comment and says so. The task's state tells the script when the session has ended.

The state of each PR is a hidden marker in the last status comment on the fork PR, written as the fork owner. At most
5 verification drafts are open upstream at once. Without the `SIGWIN_UPSTREAM_TOKEN` secret the workflow only reads
and logs what it would write. After `needs-human` or a closed draft, verification stops for that PR until you run it by hand with
`reset` (see [Operating](#operating)). To submit a verified fix, follow step 6 of the
[example](#example-one-failure-end-to-end).

## Example: one failure, end to end

This follows a real failure. Steps 2 to 5 ran live on Dec 7 with hand-filed issue #2: Copilot's fork PR
zylxjtu/kubernetes#2 and the upstream draft kubernetes/kubernetes#144755.

1. **Triage files the issue.** A triage run finds that the latest `windows-unit-master` build failed 7 tests. The agent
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
   - Copilot code review (Balanced) checks PR 1. On Dec 7 it found no issues (0 inline comments), so the round went
     on; with comments, Copilot would have addressed them first.
   - The PR's code becomes one commit on `sigwin-verify/pr-1`.
   - **PR 2** opens in `kubernetes/kubernetes` with PR 1's title, `Fix Windows infeasible resize metric expectation`:
     a draft with `/hold` and `/uncc`, and no reviewers. PR 1 becomes
     `[fork] Fix Windows infeasible resize metric expectation`.
   - It comments `/test pull-kubernetes-unit-windows-master` there.
   - PR 1 gets a comment: "🔄 Round 1 of 3: testing this PR as one commit on the upstream draft …".
4. **Prow runs the job.** The presubmit creates a Windows Server 2022 VM in Azure and runs the full unit suite, about
   35 minutes, then reports ✅ or ❌ on PR 2's commit. The watching wrapper reads the result within about 5 minutes.
5. **The script judges the result.**
   - **Fail:** it reads the JUnit files and compares them with the latest periodic build. If
     `TestRetryPendingAllocationsInfeasibleMetric` still fails, it's a *target*. Tests that also fail in the periodic
     build, such as the `kuberuntime` and `cache` failures, are *pre-existing* and don't count. PR 1 gets
     "🔧 Asked Copilot (`claude-sonnet-5.5`) to fix the remaining failures. The SIG Windows presubmits … still fail …
     **Still failing** …" with excerpts, and the same text starts an agent task on PR 1's branch. Copilot pushes a
     new commit, the review checks it, and round 2 force-pushes `sigwin-verify/pr-1` and runs `/test` again on the
     same PR 2.
   - **Pass:** this is what happened on Dec 7. The Prow job stayed ❌ because 4 other Windows unit tests also fail
     on `master`, but the target test passed and nothing new failed. PR 1 gets `prow-verified` and a comment:
     "✅ Round 1: the fix holds. Fixed: `TestRetryPendingAllocationsInfeasibleMetric` (pkg/kubelet/allocation).
     `pull-kubernetes-unit-windows-master` still fails (❌ upstream) because of 4 tests that also fail in the latest
     periodic build, without this change: …". The issue gets the same summary, and `github-actions[bot]` comments
     `@zylxjtu ✅ Verification passed …`, which notifies you. Those 4 tests get their own issues from triage.
6. **You submit PR 2.**
   1. Close PR 1, so the automation leaves `sigwin-verify/pr-1` alone.
   2. Review PR 2's diff. Kubernetes expects you to understand and be able to explain every line.
   3. Rewrite the template commit message in your own words:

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
   | `SIGWIN_UPSTREAM_TOKEN` | `zylxjtu/kubernetes`, secret of the `sigwin-upstream` environment | Upstream verification (draft PRs and `/test` upstream; status comments, labels, Copilot code review requests, and Copilot agent tasks in the fork) | **Classic**, `public_repo` scope. Fine-grained tokens can't open PRs or comment in repositories you don't own. If the code review or agent task API refuses it, verification goes on without review, or with `@copilot` comments on Auto, and says so on the fork PR. Whether `public_repo` is enough for those two APIs hasn't been tested with this token. |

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

Start at the pinned **SIG Windows CI status** issue in this repository, labeled `sigwin-status`. It lists:

- **Needs you:** upstream drafts waiting for handoff, verification that stopped, fork PRs whose draft is closed,
  `needs-human` issues, and a failed latest triage run.
- **CI health:** the collector's per-tab table from the latest triage run (result, latest build, recent results,
  test counts, outcome), the same table as in that run's summary. It's saved in triage memory as `ci_summary.json`,
  so it changes only when triage runs.
- **Open issues:** one row per `sigwin-ci` issue with its triage label, whether Copilot is assigned, its latest fork
  PR, the verification phase and round, and the upstream draft.
- **Closed in the last 7 days**, with how each was closed.
- **Recent runs** of triage, the fix workflow, and verification, with links.

[`sigwin-status.yml`](.github/workflows/sigwin-status.yml) rewrites it when a triage or fix run finishes and every 6
hours; the verification watcher rewrites it after each pass that posted a status comment. Edits notify nobody, so
it's a page to check, not an alert; the mentions from `github-actions[bot]` on fork PRs are the alerts. To refresh it
now: `gh workflow run sigwin-status.yml -R zylxjtu/sigwindows-ci-triage`, or print it without writing:
`GH_TOKEN=... python3 .github/scripts/sigwin_status.py --dry-run`.

**If GitHub turns Actions off on the fork.** GitHub can disable Actions on a fork to save compute; the fork's
Actions page then says "Workflows are not currently being run on this fork due to the scale of GitHub Actions usage".
It happened to `zylxjtu/kubernetes` between Dec 8 and 9. The Actions permissions API still reports it as enabled,
and only the **enable** button on that page turns it back on. While it's off, Copilot sessions, Copilot code review,
and verification can't run in the fork. The triage and fix workflows notice when the watcher can't start
(HTTP 422): they don't assign Copilot to that fork and say so on the issue, and the status issue lists the fork under
*Needs you* until a run starts there again. After re-enabling, add `ready-for-fix` to the issues that waited.

Triage, from this repository. It has no GitHub schedule; an external scheduler, or you, dispatches it:

```bash
gh workflow run sigwin-ci-triage.lock.yml -R zylxjtu/sigwindows-ci-triage   # Run triage now
# The same over the REST API, for an external scheduler. A fine-grained token limited to this repository with
# "Actions: read and write" is enough:
#   curl -X POST -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" \
#     https://api.github.com/repos/zylxjtu/sigwindows-ci-triage/actions/workflows/sigwin-ci-triage.lock.yml/dispatches \
#     -d '{"ref":"main"}'
gh aw run sigwin-ci-triage      # Same, through gh-aw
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
| `upstream-fix` | An open `kubernetes/kubernetes` PR already fixes the failure; no automatic Copilot fix |
| `ready-for-fix` | Added by you to request a draft PR for an issue the automation didn't fix |
| `triage-pinned` | Human-set triage label; the workflow comments but never relabels |

Every triage issue has exactly one of `fix-candidate`, `infra-flake`, or `needs-human`. When a later run's
evidence changes the classification, the agent swaps the label and explains why in a comment. It can only add
or remove those three labels, only on issues labeled `sigwin-ci`, and never on issues labeled `triage-pinned`.
To keep your own classification, set the label you want and add `triage-pinned`.

PR labels, on Copilot's PRs in `zylxjtu/kubernetes`:

| Label | Meaning |
|---|---|
| `prow-verified` | On the PR's current code, the upstream presubmits no longer show the issue's failures or any new ones. Removed when a new round starts. |
| `needs-human` | Verification stopped: the PR changes files other than Go source, 3 rounds failed, a job failed twice without test results, results stayed unreadable, or Copilot stopped changing the code. The PR's comments say which. |
| `verify-any-files` | Added by you after reviewing the diff, to let verification run on a PR that changes files other than Go source. Ignored when anyone else adds it. |

## Guardrails

- The triage agent job is read-only. Network access is limited to GitHub, TestGrid, GCS, and Prow.
  All writes go through gh-aw safe outputs, which are capped per run.
- Logs and artifacts are treated as untrusted input.
- Failures are not fixed by skipping or weakening tests. The one exception is a Windows-only skip of a test that
  exercises a Linux-only mechanism (such as pod cgroup limits), with a precedent skip cited; without a precedent,
  a skip-only fix goes to a human. Infra and flaky failures get labels, not PRs.
- Draft PRs are opened automatically only for high-confidence `fix-candidate` issues, at most 5 per run, and only
  in your forks. Upstream, automation opens only draft PRs on hold that request no reviewers, at most 5 at a time,
  and posts only `/test` there. A human rewrites the commit message and marks every upstream PR ready. Nothing is
  merged automatically.
- Code Copilot writes is never run by our workflows. `prow_verify.py` reads it through the API and copies it into
  one commit; Prow runs it, on Kubernetes infrastructure, without our tokens. PRs that change anything other than Go
  source go to a human before any `/test`.
- `SIGWIN_UPSTREAM_TOKEN` is usable only from the fork's `copilot-setup` branch, which Copilot can't push to. Still,
  don't approve workflow runs on Copilot's PRs without reading the diff.
- Linux checks on GitHub runners don't verify Windows behavior. The Windows Prow presubmits do, through the
  upstream verification drafts.
