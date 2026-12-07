# To do

## Before going live

- [x] **Read the source before `fix-candidate`.** The collector links the cited source lines at the tested commit,
      and the agent must read them and quote them with a permalink; otherwise the issue is `needs-human`.
- [x] **Confirm the daily schedule fires.** It does, but late: the Dec 5 and Dec 6 runs started at 22:16 and 22:21
      UTC instead of 15:07. GitHub delays scheduled runs under load.
- [ ] **Go live with triage.** Delete the `memory/sigwin-ci-triage` branch, remove `staged: true` from
      `sigwin-ci-triage.md`, recompile, and push. Review the first real issues and their labels.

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
      placeholder commit message and title, remove the `/uncc` line from the description, comment `/hold cancel`, and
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
- [ ] **Start verification without the session-ended trigger (option A).** The `workflow_run` trigger fires when a
      Copilot session ends, but GitHub holds the run (`action_required`) because Copilot triggered it, and the
      approval API refuses non-fork runs. Plan: the fix and triage workflows start the watcher with
      `GH_AW_AGENT_TOKEN` when they assign Copilot; the script waits up to 30 minutes for Copilot's PR to appear; a
      watcher exits at once if another is running; remove the `workflow_run` trigger. Until then, start the wrapper
      by hand after Copilot's first session.
- [ ] **Strict pass rule (implement with option A).** A round passes only when every requested Prow job is green, so
      `prow-verified` always means an all-green run. Details agreed on Dec 7:
  - Feedback to Copilot lists every failing test in three groups: still failing (target), new, and also failing on
    `master`. All must be fixed, each with the smallest change, without skipping or weakening tests.
  - `MAX_ROUNDS` goes from 3 to 5.
  - A failing test that already has an open upstream PR (for example #142372 for
    `TestGenerateAPIPodStatusSwapEnforcement`) is left alone: Copilot is told not to fix it.
  - If only such tests still fail, the PR enters a `blocked-upstream` phase: no round is used and no feedback is
    sent. A later watcher checks those upstream PRs; once they merge, it merges the latest `sigwin-ci-base` into
    Copilot's branch with GitHub's merge API (a conflict goes to `needs-human`), squashes again, and re-runs `/test`.
- [ ] **Verify fixes in the other forks** through `windows-testing` and `cluster-api-provider-azure` presubmits, with
      their own tab mapping.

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
