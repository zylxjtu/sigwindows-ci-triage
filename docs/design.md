# SIG Windows CI triage: design

## Goal

Monitor the [sig-windows-signal](https://testgrid.k8s.io/sig-windows-signal) TestGrid dashboard, find the root
cause of new failures, and propose fix pull requests. High-confidence fixes become draft PRs in forks automatically;
a human reviews every draft PR and opens every upstream PR.

The system is assembled from existing tools. It runs on GitHub Actions with
[GitHub Agentic Workflows (gh-aw)](https://github.com/github/gh-aw), GitHub issues, and the Copilot coding agent. The
custom code is two small scripts (the evidence collector and a fork-branch sync) and a few Markdown prompts. There is no service, database, or sandbox to
operate.

## Overview

```mermaid
flowchart LR
  TG[TestGrid + Prow/GCS<br/>+ upstream issues]
  subgraph R["zylxjtu/sigwindows-ci-triage"]
    C["1. Collector step<br/>(deterministic Python)"]
    A["2. Triage agent<br/>(gh-aw + Copilot)"]
    I[(sigwin-ci issues)]
    M[(repo memory:<br/>last triaged build per tab)]
    F["Fix workflow<br/>(manual: ready-for-fix label)"]
  end
  CA["3. Copilot coding agent<br/>draft PR in a fork"]
  V["4. Upstream verification<br/>Copilot code review, then draft PR + /test"]
  UP["5. Human marks the<br/>upstream PR ready"]
  TG --> C --> A --> I
  M --> C
  A --> M
  A -- "high-confidence fix-candidate" --> CA
  I -- "human adds ready-for-fix" --> F --> CA
  CA --> V
  V -- "review comments (up to 3 reviews),<br/>failures (up to 3 rounds)" --> CA
  V -- "prow-verified" --> UP
```

| Step | Runs | Output |
|---|---|---|
| 1. Collect | Each triage run, dispatched by an external scheduler or by hand, before the agent | Evidence files for each tab whose latest finished build failed and is untriaged |
| 2. Triage | Copilot agent in the gh-aw sandbox | One issue per new root cause, or a comment on an existing one, labeled `fix-candidate`, `infra-flake`, or `needs-human` |
| 3. Fix | Copilot coding agent, assigned by the triage run for up to 5 high-confidence `fix-candidate` issues, or by the fix workflow when a human adds `ready-for-fix` | Draft PR in the fork of the owning repository, based on current upstream |
| 4. Verify | `prow_verify.py` from a workflow in the fork, started just before Copilot is assigned, watching while Copilot or Prow works | Copilot code review before each Prow round (up to 3), one quiet upstream draft PR per fix, the matching Windows presubmits, and feedback to Copilot as agent tasks until they pass or 3 rounds are used |
| 5. Submit | Human | Reviews the verified change, rewrites the commit message, and marks the upstream draft ready |

## Components

| Component | File | Role |
|---|---|---|
| Collector | [`.github/scripts/collect_sigwin_failures.py`](../.github/scripts/collect_sigwin_failures.py) | Selects builds, extracts evidence, groups failures, matches issues, and proposes state |
| Triage workflow | [`.github/workflows/sigwin-ci-triage.md`](../.github/workflows/sigwin-ci-triage.md) | Trigger, permissions, network allowlist, collector step, and agent prompt |
| Runbook | [`.github/runbooks/sigwin-ci.md`](../.github/runbooks/sigwin-ci.md) | Investigation procedure, data-source URLs, and common failure patterns. Loaded at run time. |
| Priorities | [`.github/sigwin-priorities.json`](../.github/sigwin-priorities.json) | Priority-1 tabs |
| Fork sync | [`.github/scripts/sync_fork_bases.py`](../.github/scripts/sync_fork_bases.py) | Fast-forwards `sigwin-ci-base` in each fork to upstream before fixes are assigned |
| Fix workflow | [`.github/workflows/sigwin-ci-fix.md`](../.github/workflows/sigwin-ci-fix.md) | Manual path: hands an issue labeled `ready-for-fix` to the Copilot coding agent |
| Upstream verification | [`.github/scripts/prow_verify.py`](../.github/scripts/prow_verify.py), [`.github/sigwin-presubmits.json`](../.github/sigwin-presubmits.json), [`fork/.github/workflows/sigwin-prow-verify.yml`](../fork/.github/workflows/sigwin-prow-verify.yml) | Runs the Windows presubmits on fork PRs through upstream draft PRs and feeds failures back to Copilot |
| Incident store | GitHub issues labeled `sigwin-ci` | One issue per root cause, with `sigwin-sig:` signature tokens |
| State | gh-aw repo memory, `memory/sigwin-ci-triage` branch | `last_triaged.json` (tab to last triaged build ID), `pending_state.json`, and `reported_tabs.json` |

## Triage run

Within one GitHub Actions run, in this order:

1. Check out the repository and clone repo memory.
2. **Collector** writes evidence to `/tmp/gh-aw/agent/sigwin/` and a status table to the step summary: each tab's
   latest finished build, passing tabs first, then failing ones by priority, with JUnit passed, failed, and total
   counts. It runs outside the agent firewall and takes about 10 seconds for the whole dashboard.
3. **Agent** reads the evidence, investigates further where needed, and emits issues, comments, and labels as safe
   outputs. It then creates `reported_tabs.json`, listing the tabs it reported.
4. A separate **safe-outputs job** performs the GitHub writes. The **repo-memory job** pushes the state.

### Collector

**Job path.** Each tab maps to its GCS path through TestGrid's table `query` field. The fallbacks are a
`{job}.Overall` row in the table, then in the summary. This lookup order comes from k8s_test_analyzer.

**Build selection.**

- Look only at the latest finished build. Select it if it failed and is not already in `last_triaged.json`. If it
  passed, skip the tab, even if older builds failed; a failure that has already recovered is not triaged.
- Skip running builds. A build counts as finished only once its `finished.json` exists in GCS. A failed column without
  one is treated as running, so the next older build counts as the latest finished one.
- The last 10 builds are context only: the `recent` pattern and each test's recurrence count, for example `7/10` or
  `1/10`.

**Evidence.** For the selected build:

- result and tested revision from `finished.json`;
- the tested Kubernetes commit, from that revision or, for unit tests, the build log's `gitCommit=` flag, plus the
  commits of the other repositories the job checked out, from `clone-records.json`;
- artifact directories;
- failed JUnit cases with source location, SIG, feature, excerpt, full text (up to 30 cases), and recurrence;
- for each failure, up to 3 cited Kubernetes source lines at the tested commit, as permalinks. Go runtime frames
  are skipped, unit-test file names are resolved against the test package, and each file is checked to exist;
- the last 256 KB of `build-log.txt`: Ginkgo summary, error windows (Spyglass pattern plus Ginkgo `[FAILED]` and
  klog errors), and Prow job timeouts.

Each build gets an outcome: `test_failures`, `setup_failure`, `job_timeout`, `no_junit`, or `infra_failure`.

**Signatures and clusters.**

- A test failure's signature hashes its first lines of failure text, with run-specific values (times, durations,
  addresses, IPs, UUIDs, random suffixes, numbers) masked, plus the source file. The masking is adapted from
  Kubernetes Triage.
- Failures with the same signature group into a cluster across tabs.
- Infrastructure failures are signed per job, never grouped across jobs. The agent decides cross-job grouping from the
  evidence.

**Status page.** [`sigwin_status.py`](../.github/scripts/sigwin_status.py) rebuilds one issue, labeled
`sigwin-status` and found by a hidden marker, from the API: open and recently closed `sigwin-ci` issues, Copilot PRs
into `sigwin-ci-base` in each fork with their linked issue (closing references) and verification marker, the
upstream drafts' state, recent workflow runs, and the CI health table of the latest triage run. The collector
saves that table as `ci_summary.json` in repo memory, the only storage that outlives the run (hence
`max-patch-size: 65536`), and the status script renders it with the collector's own `render_summary`. `sigwin-status.yml` runs it on `workflow_run` of the triage and
fix workflows, which isn't delayed like schedules, and every 6 hours as a fallback. `prow_verify.py` runs it with
the owner's token after a pass that posted a status comment, since fork events can't start workflows here. The issue
carries no `sigwin-ci` label, so triage never matches failures to it. GitHub can also turn Actions off on a fork
without the permissions API showing it; a workflow dispatch then fails with HTTP 422. `start_verify_watcher.py`
records that in `fork_actions.json`, so the agent doesn't assign Copilot to that fork, and the status page finds the
watcher's warning annotation on the latest triage or fix run and reports the fork until a run starts there again.

**Issue matching.**

- `sigwin-ci` issues, open or closed in the last 180 days, are matched by the tokens in their bodies and comments:
  `sigwin-sig:` signatures, and `sigwin-test:` test keys (`<package dir>.<Go test>` per `--- FAIL:` line of a unit
  package, otherwise a hash of the case name). A signature changes with the error text, for example when another
  test in the same package fails first; a test key doesn't. Titles don't help: the agent wrote six different titles
  for the same apiserver failure in six runs, so gh-aw's exact-title deduplication never fires.
- A closed match decides by how it was closed: `not_planned` or `duplicate` is left alone; `completed` within 30
  days is reopened (`update-issue` with status only, limited to `[sigwin-ci] ` issues) and Copilot is unassigned
  (`unassign-from-user`, limited to `copilot-swe-agent[bot]`) so the regression can get a new fix; older ones get a
  new issue that links them. gh-aw applies safe outputs in the order the agent emits them, so the unassignment
  precedes the new assignment.
- Open `kubernetes/kubernetes` PRs are searched per failing test (`in:title,body`, one search every 2.5 seconds for
  the 30-a-minute limit) and kept only if they change files in the test's package, or under `test/e2e` for e2e
  tests; `sigwin-verify/` drafts are skipped. A match labels the failure `upstream-fix` and blocks Copilot. A failed
  lookup marks the cluster unchecked, which also blocks Copilot for that run. Package-level and infrastructure
  failures aren't searched, since bare package or job names match hundreds of PRs.
- Open `kubernetes/kubernetes` issues labeled `sig/windows` with `kind/failing-test` or `kind/flake` are fetched
  directly, because the agent's integrity filter would hide those from non-members.

**Priorities.** Tabs in `sigwin-priorities.json` are priority 1. A cluster takes the highest priority of its tabs.
Clusters sort by priority, then widest impact.

**State and errors.**

- Transient failures (network, 5xx) go to `errors` and keep the build untriaged, so it is retried.
- Permanent gaps (404, oversized files, unparsable JUnit, failure cap reached) go to `missing` and
  `truncated_failures`, and do not block the build.
- A malformed state file is ignored with a note, so it can't fail every run.
- The agent never edits the state. The collector saves the state it proposes in `pending_state.json` with a per-run
  token, and the agent lists the tabs it reported in `reported_tabs.json` with the same token. At the start of the
  next run, the collector marks only those tabs as triaged. The token matters because repo-memory pushes never
  delete files, so a list from an older run can linger. Deferred tabs, and all tabs of a run whose agent wrote no
  list, are retried.

**Outputs:** `manifest.json`, `tabs/{TAB}.json`, `tabs/{TAB}.failures.txt`, `tabs/{TAB}.build-log.txt`,
`local_issues.json`, and `upstream_issues.json` in the evidence folder; `last_triaged.json` and
`pending_state.json` in repo memory.

### Agent

- Works through clusters in order: all priority-1 root causes before any priority-2 ones.
- Merges clusters only on evidence of one root cause (the same test, error text, or failing source line), never on a
  shared area: the Dec 6 staged run merged 4 unrelated kubelet-area unit failures into one low-confidence
  `needs-human` issue, and one of them turned out to be an independent fix (issue #2).
- Comments on a tracked issue instead of creating a new one, and links upstream issues instead of repeating their
  analysis.
- Creates at most 5 issues per run, priority 1 first. Failures it doesn't reach stay untriaged for later runs.
- Classifies each root cause as product bug, test bug, CI/job config, infra/flake, or unknown. Gives a confidence level,
  the owning repository and SIG, and a proposed fix.
- Gives every issue exactly one triage label, derived from its classification: `fix-candidate` for a product bug, test
  bug, or CI/job config at high confidence in kubernetes/kubernetes, kubernetes-sigs/windows-testing,
  kubernetes/test-infra, or kubernetes-sigs/cluster-api-provider-azure, confirmed by reading the cited source at the
  tested commit; `infra-flake` for infrastructure failures and flakes; `needs-human` for everything else.
- Swaps the label on an existing issue when new evidence changes its classification, and explains why in a comment.
  Issues labeled `triage-pinned` keep their human-set label.

### Fix

**Automatic.** In the same run, the triage agent assigns up to 5 `fix-candidate` issues to the Copilot coding agent,
priority 1 first, through gh-aw's `assign-to-agent`. A new issue is referenced by the temporary ID it got in
`create_issue`; gh-aw resolves it once the issue exists. gh-aw itself enforces the gate: it reads the live issue and
assigns only if it carries both `sigwin-ci` and `fix-candidate`. The collector reports which issues already have
Copilot assigned, and the agent never assigns those again.

**Manual.** Adding `ready-for-fix` to any other issue triggers the fix workflow, which assigns the coding agent the
same way. GitHub doesn't start workflows from events made with the Actions token, so the triage run assigns directly
instead of relying on this label.

**Where the fix happens.** The PR goes to the fork of the owning repository: `zylxjtu/kubernetes`, `windows-testing`,
`test-infra`, or `cluster-api-provider-azure`. Before the agent runs, `sync_fork_bases.py` points a `sigwin-ci-base`
branch in each fork at the tip of upstream's default branch, creating it if needed and only fast-forwarding it. The
coding agent creates one `copilot/…` branch per issue from that base and opens a draft PR into it. Fixes therefore
start from current upstream code, the forks' default branches stay untouched, and the upstream PR can be opened from
the `copilot/…` branch as is. The sync is skipped while a workflow is staged, and a fork whose base can't be synced
gets no assignment.

**Instructions.** gh-aw passes only the configured `custom-instructions` to the coding agent: the smallest change the
evidence supports, no new skips, weakened assertions, or re-tagged tests to hide a failure (existing skips stay unless
the fix requires changing them; a Windows-only skip is allowed for a test that exercises a Linux-only mechanism, when
the issue proposes it and cites an existing skip for the same mechanism), unit tests and `gofmt`, and a PR description with the
evidence, the checks run, and a note that verification on Windows in Prow is still needed. The agent runs on Linux, so
for Windows-specific failures it also checks that the affected packages and tests compile with `GOOS=windows go vet`
and must not claim the failing test passes.

### Upstream verification

Prow runs Kubernetes presubmits only on PRs in the Kubernetes organizations, so verification goes through an upstream
draft PR. A workflow in the fork runs `prow_verify.py`. It is a deterministic state machine per fork PR; Copilot only
writes fixes.

**Starting it.** Reacting to the end of Copilot's session (a `workflow_run` on the `Copilot cloud agent` dynamic
workflow) doesn't work: the trigger fires, but GitHub holds every run that Copilot triggers (`action_required`) until
a human approves it, and the approval API only covers PRs from forks. Re-running a held run as the owner would
release it, but something would still have to notice it. So the triage and fix workflows start the watcher, through
`start_verify_watcher.py` with `GH_AW_AGENT_TOKEN`, just before the agent assigns Copilot; the run counts as the
owner's, and Copilot never triggers anything. The watcher waits up to 30 minutes (90 after triage) for a Copilot PR
opened after it was queued. Runs share one concurrency group with `queue: max`, so a second watcher waits for the
first instead of racing it or replacing another waiting run (the default keeps only one pending run); each check
covers every open Copilot PR anyway.

**Watching.** Scheduled runs can't be relied on to notice Prow results: GitHub fired the 20-minute schedule once in
16 hours. So while any PR is in `reviewing`, `addressing-review`, `pushed`, `testing`, or `fixing`, or Copilot is
working, the run checks
again every 5 minutes for up to 5.5 hours, then dispatches a fresh run to continue, at most 3 times (about 22 hours).
The schedule stays as a last resort.

| Phase | Entered when | Next |
|---|---|---|
| `reviewing` | New code on the fork PR whose tree hasn't been reviewed, fewer than 3 reviews so far | Wait for a Copilot code review newer than the last one; no inline comments starts the Prow round. A refused request (other than 409, already pending) or no review within 30 minutes starts the round with a note. |
| `addressing-review` | The review has inline comments | Agent task with the comments; new code is reviewed again. A session that ends without new code, or no change within 3 hours, means Copilot declined: the code goes to Prow and the pass comment lists the open comments. |
| `pushed` | New code on the fork PR, reviewed or out of reviews: squashed onto `sigwin-verify/pr-N` and force-pushed to an existing draft, but GitHub doesn't show the new head within 60 seconds | Post `/test` once the draft's head is the squashed commit, because Prow tests whatever head it reads when it handles `/test` |
| `testing` | `/test` posted on a new or updated draft | Poll the presubmit statuses on the squashed commit; a status counts only if updated after the request |
| `passed` | No target or new failure | Label `prow-verified`; comment on the issue; `github-actions[bot]` mentions the owner on the fork PR. A later round removes the label first. |
| `fixing` | Target or new failures, round < 3 | Agent task with excerpts, and the same text on the fork PR; Copilot's next push is reviewed (while reviews remain), then starts the next round. A session that ends without new code, or no change within 3 hours, hands over to a human. |
| `needs-human` | The change touches files other than Go source (unless the fork owner added `verify-any-files`), round 3 fails, a job fails twice without test results, results stay unreadable for 2 hours, or Copilot stops changing the code | Label `needs-human`; `github-actions[bot]` mentions the owner on the fork PR; the upstream draft stays open |
| `queued` | 5 verification drafts already open upstream, counting those opened earlier in the same run | Retried each run without new comments |
| `no-issue`, `no-presubmit`, `upstream-closed` | The PR has no linked issue, no tab has a presubmit, or a human closed the draft | Stop |

Results are judged only when every JUnit file of the failed jobs and the periodic build could be read; otherwise the
run waits and retries, because partial results could pass a change whose target failure sits in an unread file.

Each transition posts one comment on the fork PR with a hidden JSON marker; the next run reads the last marker
written by the fork owner, so markers from other users are ignored. A new head whose tree hasn't changed keeps the
previous result instead of starting a round. Failures are classified test by test, with the collector's JUnit and
signature code: unit jobs record one JUnit case per package, so each case is split into its failing tests by their
`--- FAIL:` lines, read in full rather than at the collector's 20 KB cap. A failing test is a target when its case
carries one of the issue's `Signatures:` or it is the same test, pre-existing when the latest periodic build of the
job's tabs fails the same test, and new otherwise, so a new failure can't hide in a package that already fails.
A package that fails without naming a test, such as a panic, is new unless the periodic build fails the same way.

**Code review and model separation.** Copilot code review (`POST /pulls/{n}/copilot-code-review`, Balanced) runs on
the fork PR before each Prow round, while reviews remain, so a review fix is tested by the same round. Balanced uses
only GPT models (three GPT-6.1 Sol reviewers and a GPT-6 Astra aggregator), and the coding agent is pinned to
`claude-sonnet-5.5`: gh-aw's `assign-to-agent.model` for the first session, and agent tasks
(`POST /agents/repos/{owner}/{repo}/tasks` with `model`, `head_ref`, and `base_ref`) for every follow-up, since an
`@copilot` comment made through the API runs on Auto. Re-assigning Copilot to its own PR with a model doesn't start
a session; the agent task does (tested on PR #2, which ran only `claude-sonnet-5.5`). The coding agent's built-in
self-review also uses Copilot code review, but it skips small changes, and PR #2's session ran none. Copilot's
review runs are dynamic runs on the PR's branch too, so busy detection counts only runs under
`dynamic/copilot-swe-agent/`. The reviewer's verdict line is ignored: before Prow it always lacks Windows CI.

**Scoped pass.** A round passes when no target or new failure remains, so a pass can leave the Prow job red; the
pass comment names the pre-existing tests so the ❌ isn't mistaken for the change. Each pre-existing failure is
another issue's job. An all-green rule was tried and dropped: the Windows presubmits are `optional: true` upstream,
so green isn't required to merge; it turned each fix into "fix everything broken in the job", with Copilot fixing
untriaged tests from a `--- FAIL:` line alone; and it made parallel fixes in one job depend on each other, which needed
upstream-fix detection and could deadlock (two drafts each waiting on the other) or duplicate fixes.

**Kubernetes rules.** The community's
[AI guidance](https://github.com/kubernetes/community/blob/master/contributors/guide/contributing.md#ai-guidance)
requires disclosing AI help in the PR description, forbids AI co-author trailers and AI-written commit messages,
and asks authors to verify AI changes before reviewers see them. The squashed commit is authored by the fork owner
with a message filled from a fixed template with facts only (failing tests, changed files, TestGrid tabs), never
Copilot's words; the draft description carries the disclosure, and the draft stays on hold. Prow's
blunderbuss requests two reviewers even on drafts, but skips any PR whose description has a `/cc` or `/uncc` line,
so the draft includes `/uncc` and nobody is pinged until the author removes it and marks the PR ready.

## Design decisions

### Two pull requests per fix

Each fix has a fork PR (PR 1), where Copilot works, and an upstream draft (PR 2), where Prow tests it. Each covers
a limit of the other side, so one PR can't do both jobs.

| | PR 1: fork | PR 2: upstream draft |
|---|---|---|
| Where | `zylxjtu/kubernetes`, `copilot/<fix>` → `sigwin-ci-base` | `kubernetes/kubernetes`, `zylxjtu:sigwin-verify/pr-N` → `master` |
| Needed because | The coding agent works only in a repository where it's enabled and can push, and opens its PR there. Copilot code review, review comments, steering Copilot, and the verification status markers all hang off that PR. | Prow runs presubmits only on `kubernetes/kubernetes` PRs; the fork has no Windows CI. |
| Content | Copilot's commits as it makes them: an "Initial plan" commit, AI-written messages, a `Co-authored-by: copilot-swe-agent[bot]` trailer, work-in-progress pushes | One squashed commit authored by the owner, with a message built from facts, updated only after a Copilot session ends and its code passes the file guard and code review |
| Seen by | The owner only | Upstream, as a draft on hold that requests no reviewers |

Why one PR doesn't work:

- **Only PR 1:** no Prow, so no Windows verification.
- **Copilot's PR targeting upstream directly:** not possible. The agent opens its PR inside the repository it works
  in, a session without write access is read-only, and the owner can't push to `kubernetes/kubernetes`.
- **An upstream PR opened from Copilot's branch** (`zylxjtu:copilot/<fix>` → `master`): GitHub allows it, but
  - Copilot's commits break the Kubernetes AI guidance: an AI-written message and an AI co-author trailer;
  - every Copilot push, including work in progress, reaches upstream, notifying SIG subscribers and redoing labels;
  - the head can move during a 35-minute Prow run, so a result can belong to another commit;
  - the file guard and code review would run after the code is already public.

The fork PR costs nothing upstream. PR 2 is the PR the owner would open anyway, opened early as a draft so the
Windows result arrives before anyone reviews it, and handed off by rewriting its commit message and marking it ready.

### Deterministic collector, agent for judgment

The collector handles work that must give the same answer every run and work on known formats:

- which build is new;
- what was already triaged;
- matching failures to issues;
- parsing TestGrid, GCS, and JUnit.

The agent handles judgment: root cause, grouping by cause, reading source, issue or comment, and the fix proposal.

Letting the agent fetch everything itself was rejected:

- The TestGrid summary has no build links and truncates messages to about 140 characters. That means about 5 fetches
  per tab before any analysis.
- JUnit files reach several MB.
- Subtle traps would have to be rediscovered every run, and a wrong guess looks as confident as a right one. Examples:
  running columns, Prow timeouts without JUnit, `[FAILED]` lines missed by the Spyglass pattern, and unit-test names
  repeated across packages.
- Inconsistent state tracking would cause duplicate or missed issues.

This follows gh-aw's
[DeterministicOps](https://github.com/github/gh-aw/blob/main/docs/src/content/docs/patterns/deterministic-ops.md)
pattern.

### gh-aw instead of a custom service

An earlier plan
([v1](https://github.com/zylxjtu/knowledge/blob/main/sigwindows_design_plan.md)) proposed a Python service with
SQLite, runner adapters, a Podman sandbox, and a separate publisher. gh-aw covers each of those:

| v1 component | gh-aw equivalent |
|---|---|
| Scheduling | `workflow_dispatch` from an external scheduler; Actions schedules started runs 10–15 hours late |
| Engines | Copilot, Claude, Codex |
| Sandbox | Firewall with domain allowlist, read-only agent job |
| Publisher | Safe outputs |
| State | Repo memory |
| Fix | Copilot coding agent |

### Reuse from k8s_test_analyzer

[k8s_test_analyzer](https://github.com/zylxjtu/k8s_test_analyzer) contributed:

- the tab-to-job lookup order from `TestGridClient.get_prowjob_name`;
- the finished-build rule from `GCSClient.is_build_finished`;
- SIG and feature extraction and XML cleanup from `JUnitParser`;
- the failure, regression, and flake guidance in its debugging guides.

Its regex job-name fallback was left out because it maps `windows-unit-master` and `windows-e2e-node-master` to paths
that don't exist. Its gcsweb scraping, whole-build downloads, and vector indexing were not needed.

### Alternatives not chosen

| Option | Reason |
|---|---|
| Copilot automations | Private or internal repos only, and actions stay within one repo, so no PRs to forks |
| OpenHands SDK | Would still need self-hosted scheduling, state, and publishing |
| HolmesGPT, Sippy, Kubernetes Triage/Kettle | Heavy dependencies, or require BigQuery, Postgres, or Redis. Ideas borrowed only. |
| Own Windows runner for verification | SIG Windows' unit script runs on a free `windows-2022` runner, reproduced the CI failure, and runs the full suite in 27 minutes. But the runner has 4 vCPUs instead of the CI VM's 8, a full-suite run failed `pkg/controller`, which CI doesn't, and node and cluster e2e jobs would each need their own setup. The Prow presubmits are the real environments. |
| Presubmits on a non-draft upstream PR | Would start every always-run presubmit and request reviewers for unverified AI changes |

## Security and guardrails

- The agent job is read-only. Its network is limited to GitHub, TestGrid, GCS, and Prow.
- GitHub writes go through typed safe outputs, capped per run: 5 issues, 10 comments, 10 label additions, and 10
  label removals. Label changes are limited to the three triage labels on issues labeled `sigwin-ci`, and comments and
  labels are restricted to issues, so the workflow has no pull-request write permission.
- Logs, JUnit text, artifacts, and issue bodies are untrusted data. The prompt and runbook say so, and the agent sees
  excerpts rather than raw logs.
- Each run is capped at 500 AI credits and 45 minutes.
- Draft PRs are automatic only for high-confidence `fix-candidate` issues, at most 5 per run, only in the four forks,
  and only while gh-aw confirms the labels. Upstream, automation opens only draft PRs on hold with no reviewers, at
  most 5 at a time, and comments only `/test`. A human marks every upstream PR ready. Nothing merges automatically.
- The upstream verification token is a classic PAT acting as the fork owner. It is a secret of the fork's
  `sigwin-upstream` environment, which only the `copilot-setup` branch may use, so workflows written on Copilot's
  branches can't read it even if their runs are approved. Only the verification script uses it, from a workflow that
  checks out this repository's code, which only the owner can change. The script never builds or runs the fix; Prow
  does, without the token. Fixes that change anything other than Go source go to a human before any `/test`.
- Linux checks on GitHub runners don't verify Windows behavior. The Windows Prow presubmits on the verification
  drafts do.

## Rollout

Both workflows started in staged mode, which previews writes without making them. The manual fix path is now live;
triage is still staged. See the [README](../README.md#rollout) for the steps from preview to live.

## Limitations and future work

The actionable list is in [TODO.md](../TODO.md).

- **Agent tools.** Expose bounded tools to the agent through gh-aw MCP Scripts, ported from k8s_test_analyzer's MCP
  tools: list artifacts, read a byte range, grep a file, and find the pass-to-fail regression with a revision compare
  link. This would replace raw `curl` in deeper investigations.
- **Coverage.** Only the latest finished build per tab is triaged, so a failure that recovers before the next run
  is never reported. Also 30 failed cases per build and a 256 KB log tail. The full
  failure text is kept, and gaps are reported in `missing` and `truncated_failures`.
- **Fix capacity.** The Copilot coding agent has a 59-minute session limit. A Kubernetes unit-test fix took one
  8-minute session.
- **Verification coverage.** Only `kubernetes/kubernetes` fixes are verified upstream. No `kubernetes/kubernetes`
  presubmit runs Windows Server 2025 or Hyper-V, so those tabs go to a human; a 2025-only failure isn't sent to the
  2022 job, which could pass it without running it. A round passes only if every target test ran and passed in the
  presubmit, since presubmits can focus or skip differently from the periodic jobs. Each round takes a full presubmit
  run (about 35 minutes for unit tests, longer for e2e).
- **Outcome tracking.** Not implemented yet: recurrence after a fix merges.
