# To do

## Before going live

- [ ] **Read the source before `fix-candidate`.** Require the agent to fetch the cited file at the tested revision
      (`raw.githubusercontent.com/kubernetes/kubernetes/{SHA}/{PATH}`, with the SHA after `+` in the revision) and
      quote the relevant lines with a permalink. If the code contradicts the diagnosis or can't be fetched, label the
      issue `needs-human`. Optionally have the collector add each failure's line number and source URL.
- [ ] **Confirm the daily schedule fires.** Check for a `schedule` run after 15:07 UTC. If none appears, test with a
      temporary every-5-minutes workflow, or open a GitHub support ticket.
- [ ] **Go live with triage.** Delete the `memory/sigwin-ci-triage` branch, remove `staged: true` from
      `sigwin-ci-triage.md`, recompile, and push. Review the first real issues and their labels.

## Fix path

- [ ] **Add the `GH_AW_AGENT_TOKEN` secret** (fine-grained token for this repo and the four forks; see the README).
- [ ] **Check that the Copilot coding agent can build and unit-test Kubernetes** in `zylxjtu/kubernetes` within its
      59-minute session limit. Add `.github/workflows/copilot-setup-steps.yml` to the fork if it needs a toolchain.
- [ ] **Go live with fixes.** Remove `staged: true` from `sigwin-ci-fix.md`, recompile, push, and try `ready-for-fix`
      on one high-confidence issue.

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
