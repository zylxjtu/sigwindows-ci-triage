---
description: Triage of SIG Windows TestGrid failures. Files one evidence-backed issue per root cause.
on:
  # Started only by workflow_dispatch, from an external scheduler: GitHub started the daily schedule 10-15 hours late
  # every time, while dispatched runs start within seconds.
  workflow_dispatch:
permissions:
  contents: read
  issues: read
  pull-requests: read
engine: copilot
timeout-minutes: 45
max-ai-credits: 500
network:
  allowed:
    - defaults
    - github
    - testgrid.k8s.io
    - storage.googleapis.com
    - prow.k8s.io
tools:
  github:
    toolsets: [repos, issues, pull_requests]
  bash: ["curl", "jq", "grep", "head", "tail", "cat", "wc"]
  repo-memory:
    description: "Last triaged build per TestGrid tab"
    file-glob: ["*.json"]
    max-patch-size: 65536  # ci_summary.json, the run's CI health table for the status issue, changes every run
imports:
  - ../runbooks/sigwin-ci.md
steps:
  - name: Collect SIG Windows failure evidence
    timeout-minutes: 10
    env:
      GH_TOKEN: ${{ github.token }}
    run: python3 .github/scripts/collect_sigwin_failures.py
  - name: Sync fork base branches with upstream
    timeout-minutes: 5
    env:
      GH_TOKEN: ${{ secrets.GH_AW_AGENT_TOKEN }}
    run: >-
      python3 .github/scripts/sync_fork_bases.py
      zylxjtu/kubernetes zylxjtu/windows-testing zylxjtu/test-infra zylxjtu/cluster-api-provider-azure
      --skip-if-staged .github/workflows/sigwin-ci-triage.md
  # Started before the agent assigns Copilot, because GitHub holds workflow runs that Copilot triggers. The watcher
  # waits for Copilot's PR, then follows it through the upstream presubmits.
  - name: Start the upstream verification watcher
    timeout-minutes: 2
    env:
      GH_TOKEN: ${{ secrets.GH_AW_AGENT_TOKEN }}
    run: >-
      python3 .github/scripts/start_verify_watcher.py zylxjtu/kubernetes --wait-for-copilot 90
      --skip-if-staged .github/workflows/sigwin-ci-triage.md
safe-outputs:
  create-issue:
    title-prefix: "[sigwin-ci] "
    labels: [sigwin-ci]
    max: 5
    deduplicate-by-title: true
  add-comment:
    target: "*"
    pull-requests: false
    max: 10
  add-labels:
    allowed: [fix-candidate, infra-flake, needs-human, upstream-fix]
    max-labels: 1                 # each call adds exactly one triage label
    pull-requests: false
    required-labels: [sigwin-ci]  # only issues this workflow created
    target: "*"
    max: 10
  remove-labels:
    allowed: [fix-candidate, infra-flake, needs-human, upstream-fix]
    required-labels: [sigwin-ci]
    pull-requests: false
    target: "*"
    max: 10
  update-issue:
    status:                          # only to reopen a regression; title and body stay as filed
    body: false                      # gh-aw allows body edits unless disabled; titles need opting in
    target: "*"
    required-title-prefix: "[sigwin-ci] "
    required-labels: [sigwin-ci]
    max: 5
  unassign-from-user:
    allowed: ["copilot-swe-agent[bot]"]  # frees a reopened regression for a new Copilot session
    target: "*"
    required-title-prefix: "[sigwin-ci] "
    required-labels: [sigwin-ci]
    max: 5
  assign-to-agent:
    name: copilot
    # Copilot code review checks the fix with GPT models only, so the writer is Claude; prow_verify.py
    # keeps the same model (CODING_MODEL) for follow-up sessions.
    model: claude-sonnet-5.5
    target: "*"
    required-labels: [sigwin-ci, fix-candidate]  # gh-aw checks these on the live issue before assigning
    max: 5
    pull-request-repo: zylxjtu/kubernetes
    allowed-pull-request-repos:
      - zylxjtu/windows-testing
      - zylxjtu/test-infra
      - zylxjtu/cluster-api-provider-azure
    base-branch: sigwin-ci-base  # kept at upstream's tip by the sync step
    custom-instructions: >-
      Fix the failure described in this issue with the smallest change the evidence supports. Do not add skips,
      weaken assertions, or retag tests to hide a failure, and keep existing skips unless the fix requires changing
      them. The one allowed new skip: when the issue's proposed fix says the test exercises a Linux-only mechanism
      and cites an existing skip for that mechanism, skip the test on Windows only (runtime.GOOS == "windows"), with
      a skip message that names the mechanism. Run the relevant unit tests and gofmt. Your environment is Linux: if the failure is
      Windows-specific, also check that the affected packages and their tests compile for Windows with
      GOOS=windows go vet, and do not claim the failing test now passes. In the draft PR description, include the
      failing TestGrid and Prow links, the root cause, a summary of the change, the checks you ran with their
      results, and a note that verification on Windows in Prow is still required. The base branch tracks upstream,
      so keep the change ready to propose upstream as is.
    github-token: ${{ secrets.GH_AW_AGENT_TOKEN }}
---

# SIG Windows CI triage

A setup step has already collected the evidence into `/tmp/gh-aw/agent/sigwin/`. Start there. Use the
runbook URLs only when you need more than the collected excerpts.

| File | Contents |
|---|---|
| `manifest.json` | Per tab: `priority` (1 or 2), the `latest_build` and its `result` with JUnit `passed`, `failed`, and `total` counts, `recent` results (newest first; P pass, F fail, K flaky, R running), the selected build (the latest finished build, selected only if it failed), whether it is `new` since the last triage, and its `outcome` (`test_failures`, `setup_failure`, `job_timeout`, `no_junit`, `infra_failure`). `clusters` groups new failures by error `signature` across tabs, with the `test_keys` of their tests, `local_issues` (open issues that carry the signature or one of the test keys), and `closed_issues` (issues closed in the last 180 days that do, newest first, with `state_reason`, `days_closed`, and `copilot_assigned`), and `upstream_prs` (open `kubernetes/kubernetes` PRs that name a failing test and change files in its package, or under `test/e2e`; `upstream_prs_checked` is false when the lookup failed); a cluster's `priority` is that of its highest-priority tab. |
| `tabs/{TAB}.json` | Selected build: Prow link, result, tested revision, `repo_commits` (the commit of each repository the job tested, including `kubernetes/kubernetes`), artifact directories, and failed tests with excerpt, source location, `source` (up to 3 cited Kubernetes source lines at the tested commit, each with a `url` permalink and a `raw_url`), owning SIG and feature, recurrence in recent builds, signature, and `test_keys`. |
| `tabs/{TAB}.failures.txt` | Full JUnit failure text. |
| `tabs/{TAB}.build-log.txt` | Ginkgo summary, result lines, error windows, and tail of `build-log.txt`. |
| `local_issues.json` | Open `sigwin-ci` issues in this repository, with the signatures and test keys each one covers and whether Copilot is already assigned (`copilot_assigned`). |
| `closed_issues.json` | `sigwin-ci` issues closed in the last 180 days, with the same fields plus `state_reason` (`completed`, `not_planned`, or `duplicate`), `closed_at`, and `days_closed`. |
| `fork_bases.json` | Sync status of the `sigwin-ci-base` branch in each fork: `created`, `updated`, `up-to-date`, `staged`, or `error`. |
| `fork_actions.json` | Whether the verification watcher started in `zylxjtu/kubernetes`: `started`, `disabled` (GitHub turned Actions off on the fork, so Copilot can't run there either), `error`, `staged`, or `no-token`. |
| `upstream_issues.json` | Open `kubernetes/kubernetes` issues labeled `sig/windows` with `kind/failing-test` or `kind/flake`. |

## Tools

- Read files with the `view` tool, using line ranges for large files, and search them with the `grep` tool.
- The shell allows only `cat`, `curl`, `date`, `echo`, `grep`, `head`, `jq`, `ls`, `printf`, `pwd`, `sort`,
  `tail`, `uniq`, `wc`, and `yq`, alone or in pipes. Everything else is denied, including `python3`, `sed`,
  `awk`, `cut`, `cp`, `mkdir`, and heredocs. Do not retry a denied command; use an allowed one instead.
- Query JSON with `jq`. For example, in `/tmp/gh-aw/agent/sigwin/`:
  - `jq '.tabs[] | select(.new) | {tab, priority, outcome, failed, total}' manifest.json`
  - `jq '.clusters[] | {signature, priority, kind, tabs, tests, test_keys, sigs, local_issues, closed_issues, upstream_prs, upstream_prs_checked, upstream_candidates}' manifest.json`
  - `jq '.failures[] | {name, location, recurrence, signature, excerpt}' tabs/{TAB}.json`
  - `jq '.failures[] | {name, source}' tabs/{TAB}.json`
- Read source lines with `curl` from `raw.githubusercontent.com`, for example lines 530 to 560:
  `curl -s {RAW_URL} | head -n 560 | tail -n 31`. For another file or repository, use
  `https://raw.githubusercontent.com/{ORG}/{REPO}/{COMMIT}/{PATH}` with the commit from `repo_commits`, and link
  to it as `https://github.com/{ORG}/{REPO}/blob/{COMMIT}/{PATH}#L{LINE}`.

## Steps

1. Read `manifest.json`. If `new` is empty, call `noop` and stop. A tab's `errors` are transient fetch
   failures that will be retried next run; `missing` lists evidence that does not exist (for example
   no `finished.json`); `truncated_failures` counts failed cases beyond those collected. Never treat
   missing data as passing.
2. Work through `clusters` in order: every priority-1 cluster before any priority-2 cluster, then widest
   impact first. Priority-1 tabs are listed in `.github/sigwin-priorities.json`. Merge clusters only when
   the evidence shows one root cause: the same test failing the same way on several tabs or release
   branches, the same error text, the same failing source line, or several jobs hitting the Prow timeout
   for the same reason. A shared feature, package area, or SIG is not evidence, and neither is a guess
   that failures are probably related: keep those clusters as separate root causes and investigate each
   on its own, because a merged issue is only as confident as its weakest part and gets no automatic fix.
   A merged root cause takes the highest priority of its clusters.
3. For each root cause:
   - **Fixed upstream** (`upstream_prs` is not empty): an open upstream PR already fixes it, so it never gets a
     Copilot fix. Handle the local issue as below (tracked, closed, or new), with these differences: the label is
     `upstream-fix` (relabel an open issue that has another triage label), every comment and new issue links the
     PRs, a reopened issue keeps its assignees, and a new issue needs no deep investigation: give the failure
     evidence and the PRs, and say what each changes.
   - **Tracked here** (the cluster has `local_issues`, or an open local issue clearly describes it): add
     one comment with the new tabs, build links, any new evidence, and the new signature and test tokens. Do
     not create an issue. If the new evidence changes the issue's classification, relabel it as described in
     step 5. If the issue is labeled `upstream-fix` but `upstream_prs` is empty and `upstream_prs_checked` is
     true, the upstream PR was closed or merged and the test still fails: investigate it like a new root cause and
     relabel it.
   - **Closed here** (no `local_issues`, but `closed_issues`; go by the newest):
     - `state_reason` is `not_planned` or `duplicate`: a human decided. Do nothing: no issue, no comment, no
       reopening. Name it in the final `noop` message.
     - `completed` and `days_closed` is 30 or less: the failure came back. Reopen that issue with
       `update_issue` (`status: "open"`, nothing else) and add one comment that starts with `Regressed:` and
       gives the new tabs, build links, evidence, and the signature and test tokens. Investigate it like a new
       root cause and relabel it as described in step 5 if the classification changed. If `copilot_assigned`
       is true, remove Copilot with `unassign_from_user` (assignee `copilot-swe-agent[bot]`) so a new fix can
       start. Reopening uses no issue slot. Never use `update_issue` for anything else: never close an issue,
       and never change a title or body.
     - `completed` and `days_closed` is more than 30: create a new issue whose Summary starts with
       `Regression of #N`.
   - **Tracked upstream** (see `upstream_candidates` and `upstream_issues.json`): create a short local
     issue that links the upstream issue and adds only new evidence.
   - **New**: investigate per the runbook, then create one issue. For a code cause (`test_failures`), read
     the failing test at the tested commit from its `source` lines, then the code it calls, until you can
     state what the test expects, what it got on Windows, and why. A confidence or label that rests on
     source you did not read is not allowed. If the source can't be read (fetch errors), say so in the
     issue and label it `needs-human`.

   Create at most 5 issues per run. Spend them on priority-1 root causes first, and use only the
   slots left over for priority 2. Leave remaining root causes for the next run. Work through root
   causes one at a time in that order, investigating each fully before filing it, and keep going until
   you have created 5 issues or handled every root cause. The run allows about 40 minutes, so time is
   rarely the limit: never stop early to save effort, and defer a root cause only when the run is close
   to its time limit. Comments on tracked issues use no issue slot, so always add them. Investigate
   fully before filing because a shallow issue does lasting harm: later runs treat it as tracked and only
   add comments, so its failure stays parked as `needs-human`.
4. Issue format:
   - Title: the root cause in a few words, plus the affected job or test area.
   - Sections: Summary; Affected tabs and builds (one line per tab: its TestGrid link from `testgrid_url`, the Prow
     link, `recent` pattern, recurrence);
     Classification; Confidence (high, medium, or low, and what would confirm it); Evidence (short
     excerpts with artifact URLs, and the relevant source lines quoted with their permalink at the tested
     commit); Owning repo and SIG; Proposed fix; Verification needed.
   - Last line: `Signatures: sigwin-sig:{SIGNATURE} ... sigwin-test:{TEST_KEY} ...` with the signature and
     every `test_keys` entry of every merged cluster. The collector uses these tokens to match future
     failures to this issue, the test keys even when the error text changes, so include new ones in
     comments too.
5. Labels: give every issue exactly one triage label, derived from its classification:

   | Classification | Condition | Label |
   |---|---|---|
   | Any: an open upstream PR fixes it | The cluster has `upstream_prs` | `upstream-fix` |
   | Product bug, test bug, or CI/job config | Confidence high, the owning repo is one of the four in the runbook, and you read the cited source at the tested commit and it supports the diagnosis | `fix-candidate` |
   | Infra/flake: infrastructure failures, Prow timeouts, or flakes (low `recurrence` in recent builds) | Any confidence | `infra-flake` |
   | Anything else: unknown, medium or low confidence, another owning repo, missing or contradictory evidence, or source that could not be read or does not support the diagnosis | | `needs-human` |

   - Before choosing `fix-candidate`, read the code the fix would change: start from the failure's `source` lines
     with about 15 lines of context, and follow calls as needed. Base the diagnosis and the proposed fix on what the
     code does, not on what the error message suggests.
   - A skip is a valid proposed fix only when the test exercises a mechanism Windows doesn't have (for example
     pod cgroup limits or tmpfs) and `kubernetes/kubernetes` already skips another test on Windows for the same
     mechanism. Cite that skip with its permalink at the tested commit, name the mechanism, and propose a
     Windows-only skip (`runtime.GOOS == "windows"`) whose message names it. If Windows is meant to support the
     behavior, or you can't show that it isn't, the failure may be a product gap: if a skip is the only fix you
     can see, label the issue `needs-human`.
   - `fix-candidate` starts an automatic draft PR (step 6), so reserve high confidence for diagnoses where the code
     you read shows the cause and the fix is clear.
   - Choose one primary classification: what the proposed fix would change. For example, a test that panics
     on unexpected output from a broken environment is a test bug if the fix changes the test.
   - New issues: pass the label in `create_issue`.
   - Existing issues: relabel only when new evidence in this run changes the classification. Use
     `remove_labels` for the old triage label and `add_labels` for the new one, and in the same comment
     state the old label, the new label, and the evidence for the change. If the issue has `ready-for-fix`
     and is no longer a `fix-candidate`, say so at the top of the comment.
   - Never relabel an issue that has the `triage-pinned` label; a human has fixed its classification. You
     may still comment with new evidence, and say there if it suggests a different label.
6. Automatic fixes: request a draft PR from the Copilot coding agent for up to 5 `fix-candidate` issues per run,
   priority 1 first.
   - New issue: give it a `temporary_id` in `create_issue`, for example `aw_fix1`, and pass that ID as
     `issue_number` to `assign_to_agent`.
   - Never for a root cause whose clusters have `upstream_prs`, or have `upstream_prs_checked` false: the fix may
     already exist.
   - Existing issue: only one you relabeled to `fix-candidate` in this run, or reopened as a regression in this
     run with the `fix-candidate` label, whose `copilot_assigned` is false or from which you removed Copilot in
     this run. Emit `unassign_from_user` before `assign_to_agent`. Never assign an issue that still has Copilot
     assigned.
   - Set `pull_request_repo` to the fork of the owning repo: `kubernetes/kubernetes` → `zylxjtu/kubernetes`,
     `kubernetes-sigs/windows-testing` → `zylxjtu/windows-testing`, `kubernetes/test-infra` → `zylxjtu/test-infra`,
     `kubernetes-sigs/cluster-api-provider-azure` → `zylxjtu/cluster-api-provider-azure`.
   - Skip forks whose status in `fork_bases.json` is `error`, and say so in the issue body or comment.
   - Skip a fork whose status in `fork_actions.json` is `disabled`: GitHub turned Actions off there, and Copilot's
     sessions run on Actions. Keep the `fix-candidate` label, and say in the issue body or comment that the fix
     waits for Actions to be re-enabled at `https://github.com/{FORK}/actions`, then for `ready-for-fix` to be
     added.
   - The fix instructions are configured in the workflow; do not repeat them.
7. Record progress: use the `create` tool to write `/tmp/gh-aw/repo-memory/default/reported_tabs.json` as
   `{"token": "{STATE_TOKEN}", "tabs": [...]}`. The token is `state_token` from `manifest.json`. List a tab
   only if every root cause in it was reported in this run, as a new issue or a comment; leave out tabs with
   any root cause you deferred. The next run marks only the listed tabs as triaged, so deferred tabs come back,
   and their already reported root causes then match their issues. Do not change any other file in that
   folder; memory is saved automatically after the run.
