# To do

## Before going live

- [x] **Read the source before `fix-candidate`.** The collector links the cited source lines at the tested commit,
      and the agent must read them and quote them with a permalink; otherwise the issue is `needs-human`.
- [ ] **Confirm the daily schedule fires.** Check for a `schedule` run after 15:07 UTC. If none appears, test with a
      temporary every-5-minutes workflow, or open a GitHub support ticket.
- [ ] **Go live with triage.** Delete the `memory/sigwin-ci-triage` branch, remove `staged: true` from
      `sigwin-ci-triage.md`, recompile, and push. Review the first real issues and their labels.

## Fix path

- [x] **Add the `GH_AW_AGENT_TOKEN` secret** (fine-grained token for this repo and the four forks; see the README).
      Once triage is live, this turns on automatic draft PRs for high-confidence `fix-candidate` issues and the
      `sigwin-ci-base` sync.
- [x] **Add Copilot setup steps to `zylxjtu/kubernetes`.** `copilot-setup-steps.yml` on `master` installs the Go
      version from `sigwin-ci-base`.
- [ ] **Check that the Copilot coding agent can build and unit-test Kubernetes** within its 59-minute session limit,
      using a hand-filed `ready-for-fix` issue for one `windows-unit-master` failure.
- [ ] **Watch the first automatic fix end to end.** Assignment by temporary ID, the label gate, and the
      `sigwin-ci-base` sync are verified in gh-aw's code and in tests, not yet in a live run. Check the first draft PR
      targets `sigwin-ci-base` and contains only the fix.
- [x] **Go live with the manual path.** Removed `staged: true` from `sigwin-ci-fix.md`.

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
