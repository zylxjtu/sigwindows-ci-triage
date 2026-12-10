# To do

## Before going live

- [x] **Read the source before `fix-candidate`.** The collector links the cited source lines at the tested commit,
      and the agent must read them and quote them with a permalink; otherwise the issue is `needs-human`.
- [x] **Confirm the daily schedule fires.** It does, but late: the Dec 5 and Dec 6 runs started at 22:16 and 22:21
      UTC instead of 15:07. GitHub delays scheduled runs under load.
- [x] **Drop the GitHub schedule.** After going live it started every run 10–15 hours late (Dec 8 04:17, Dec 9 01:17,
      Dec 10 05:40 for a 15:07 schedule), so triage now runs only on `workflow_dispatch`.
- [ ] **Set up the external trigger** that dispatches triage daily, with a fine-grained token limited to this
      repository and "Actions: read and write". Until it exists, triage runs only when dispatched by hand.
- [x] **Go live with triage** (Dec 7), after four staged previews. Deleted the memory branch and removed
      `staged: true`. The superseded verification draft kubernetes/kubernetes#144755 and fork PR #2 were closed.
- [ ] **Review the first live issues, labels, and fixes**, including both proposed Windows-only skips (cache and
      swap tests) and whether the cited precedent skips cover the same mechanism.

- [x] **Match failures to closed issues and by test.** Test keys (`sigwin-test:`) as well as signatures; issues closed
      in the last 180 days are matched too. Closed as not planned or duplicate: left alone; completed within 30 days:
      reopened, with Copilot unassigned so it can fix the regression; older: a new issue linking the old one.
- [ ] **Watch the first reopened regression**, in particular that removing `copilot-swe-agent[bot]` and assigning
      Copilot again starts a new session. Issues filed before Dec 8 carry no `sigwin-test:` tokens until triage next
      comments on them.

- [x] **See upstream PRs.** The collector finds open `kubernetes/kubernetes` PRs that name a failing test and change its
      package; such failures get `upstream-fix` and no Copilot fix. Checked on Dec 8: all five unit failures map to
      #144761, and #142372 (names the swap test, changes `pkg/kubelet/userns`) is excluded.
- [ ] **Watch the first run with `upstream-fix`**: #2–#5 and #7 should be relabeled and linked to #144761.

- [x] **One status page.** The pinned `sigwin-status` issue, rewritten after each triage or fix run and each
      verification pass that changed something.

- [x] **Notice when GitHub turns Actions off on a fork** (it did on `zylxjtu/kubernetes`, Dec 8–9). No Copilot
      assignment to that fork, a note on the issue, and an entry under *Needs you* on the status issue. Only the fork's
      Actions page can re-enable it.

## Fix path

- [x] **Add the `GH_AW_AGENT_TOKEN` secret** (fine-grained token for this repo and the four forks; see the README).
      Once triage is live, this turns on automatic draft PRs for high-confidence `fix-candidate` issues and the
      `sigwin-ci-base` sync.
- [x] **Add Copilot setup steps to `zylxjtu/kubernetes`.** `copilot-setup-steps.yml` lives on `copilot-setup`, the
      fork's default branch (upstream plus that one file), and installs the Go version from `sigwin-ci-base`.
      `master` stays identical to upstream.
- [x] **Check that the Copilot coding agent can build and unit-test Kubernetes.** The hand-filed issue #1 for one
      `windows-unit-master` failure produced zylxjtu/kubernetes#1 in an 8-minute agent session: one test file
      changed, the targeted Linux test and `GOOS=windows go vet` pass. The fix is not yet run on Windows.
- [ ] **Watch the first automatic fix end to end.** The fork sync, base branch, custom instructions, and coding agent
      worked in the manual run on issue #1. Assignment by temporary ID and the label gate are verified only in
      gh-aw's code and in tests.
- [ ] **Upstream handoff checklist.** The verification draft already has one commit without the "Initial plan"
      commit or a `Fixes #N` line. Before marking it ready: close the fork PR, review the change, rewrite the
      template commit message and title, remove the `/uncc` line from the description, comment `/hold cancel`, and
      fill in the rest of the Kubernetes PR template. See the README's example.
- [ ] **Setup steps for the other forks, when a fix first routes there.** Same layout as `zylxjtu/kubernetes`: a
      `copilot-setup` default branch with `copilot-setup-steps.yml`. `cluster-api-provider-azure` first: `make test`
      installs tools and envtest binaries that may not pass the agent's firewall. `test-infra` likely works with Go's
      automatic toolchain download. `windows-testing` has no root Go module and probably needs none.
- [x] **Go live with the manual path.** Removed `staged: true` from `sigwin-ci-fix.md`.

## Upstream verification

- [x] **Create the `sigwin-upstream` environment in `zylxjtu/kubernetes`**, limited to the `copilot-setup` branch.
- [x] **Add the `SIGWIN_UPSTREAM_TOKEN` secret to the `sigwin-upstream` environment**: a classic PAT with
      `public_repo`.
- [x] **Watch the first live round** (Dec 7, issue #2): Copilot's fix (zylxjtu/kubernetes#2, one file, 8-minute
      session) went to kubernetes/kubernetes#144755 as one commit authored by the owner, with no reviewers requested
      and only `pull-kubernetes-unit-windows-master` run. The target test passed on Windows; the job's 5 other failures
      also fail in the periodic build, so round 1 passed. The watcher reported 2 minutes after Prow finished, and
      `github-actions[bot]` mentioned the owner.
- [x] **Start verification without the session-ended trigger (option A).** The `workflow_run` trigger fired when a
      Copilot session ended, but GitHub held the run (`action_required`) because Copilot triggered it. The fix and
      triage workflows now start the watcher with `GH_AW_AGENT_TOKEN` just before assigning Copilot, the watcher
      waits for Copilot's PR, and the trigger is gone.
- [x] **Strict pass rule, then back to the scoped rule.** An all-green rule (with `blocked-upstream` for failures that
      had an open upstream fix, 5 rounds) was built and dropped before it ran live: the Windows presubmits are
      optional upstream, it grew each PR into unrelated fixes, and parallel fixes in one job could deadlock or
      duplicate each other. A round passes again when the issue's failures are fixed and nothing new fails; 3 rounds.
- [ ] **Watch the first automatic start** on the next `ready-for-fix` or live triage assignment: the watcher starts
      before Copilot is assigned and picks up the PR without a manual run.
- [x] **Copilot code review before each Prow round.** Up to 3 reviews per PR at Balanced (GPT models); comments go
      back to Copilot, and comments it declines are listed on pass. The coding agent is pinned to `claude-sonnet-5.5`,
      with follow-ups as agent tasks so they keep that model. Tested by hand on PR #2: the review request and an agent
      task with `head_ref` both work with the owner's OAuth token.
- [ ] **Watch the first live review round**, including whether `SIGWIN_UPSTREAM_TOKEN` (classic, `public_repo`) may
      request reviews and start agent tasks; the fork PR says so if either falls back.
- [x] **Pass only targets that ran.** A round passes only if every target test ran and passed in the presubmit
      JUnit; e2e presubmits can focus or skip differently from the periodic jobs (serial-slow skips a
      graceful-shutdown test the periodic job runs).
- [ ] **Windows Server 2025 presubmit.** `capz-windows-master-2025` is unmapped, so 2025-only failures go to a human
      instead of the 2022 job. Branch `capz-windows-2025-presubmit` in `zylxjtu/test-infra` adds
      `pull-kubernetes-e2e-capz-windows-2025` (the 2022 presubmit with `preset-capz-windows-2025`, optional, not
      always-run, not forked per release). Rewrite its placeholder commit message, open the PR in
      `kubernetes/test-infra` with the AI disclosure, and once it merges map the 2025 tab to it in
      `.github/sigwin-presubmits.json`.
- [ ] **Verify fixes in the other forks** through `windows-testing` and `cluster-api-provider-azure` presubmits, with
      their own tab mapping.
- [ ] **Combine verified drafts by category**, for example every passed fix for `windows-unit-master`, into one
      upstream PR, the way kubernetes/kubernetes#144761 combined five unit-test fixes by hand. Today each fix gets its
      own draft (#144760 duplicated part of #144761). Open questions:
  - When to combine: on demand (a workflow input listing the category), or automatically once N fixes in a category
    have passed.
  - How: one commit per fix on a new branch, keeping each fix reviewable, then one Prow round on the combined
    branch, since fixes that pass alone can conflict or interact.
  - Afterwards: close the individual drafts and fork PRs with a link to the combined PR, and point each issue at it.
  - Review cost: one PR spanning several OWNERS areas (kubelet, apiserver) needs approvers from each, and reviewers
    may ask for a split; keep categories to one Prow job.

## Future

- [ ] **File issues in `kubernetes-sigs/windows-testing` instead of this repository**, once the triage quality is
      proven. Needs:
  - `target-repo: kubernetes-sigs/windows-testing` on `create-issue`, `add-comment`, `add-labels`, and `remove-labels`,
    with a token or GitHub App that may write issues there.
  - Agreement from SIG Windows maintainers on bot-filed issues, the title prefix, and the label names.
  - The triage labels (`sigwin-ci`, `fix-candidate`, `infra-flake`, `needs-human`, `triage-pinned`) created in that
    repository.
  - The collector's `--repo` pointed at that repository, so signature matching finds existing issues there.
  - The fix workflow triggered from that repository's labels, or kept here with issues mirrored.
- [ ] **Label check in the collector.** Flag open `sigwin-ci` issues with zero or several triage labels in the manifest
      and run summary, so the agent fixes them.
- [ ] **Bounded agent tools.** Port k8s_test_analyzer's MCP tools as gh-aw MCP Scripts: list artifacts, read a byte
      range, grep a file, and find the pass-to-fail regression with a revision compare link.
- [ ] **Outcome tracking.** Follow fix PR checks, and after a merge, confirm the failure stopped on builds that include
      the fix before closing the issue.
- [ ] **Cost and volume limits.** Consider `max-daily-ai-credits` and issue `expires` once usage is known.
- [ ] **Deeper evidence.** Fetch Windows node logs (kubelet, containerd, HNS) when the error points at the node, and
      logs beyond the 256 KB build-log tail.
- [ ] **Windows environment for the coding agent.** It runs on Ubuntu, so Windows-only tests can't run in its
      session. GitHub supports Windows for the agent only on larger GitHub-hosted or self-hosted runners (set
      `runs-on` in `copilot-setup-steps.yml`), and the agent's firewall doesn't work there.
