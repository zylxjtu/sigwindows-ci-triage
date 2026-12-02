---
description: Hands an approved triage issue to the Copilot coding agent, which opens a draft PR in the matching fork.
on:
  issues:
    types: [labeled]
    names: [ready-for-fix]
permissions:
  contents: read
  issues: read
engine: copilot
timeout-minutes: 10
safe-outputs:
  staged: true  # Preview only. Remove to let the workflow write to GitHub.
  assign-to-agent:
    name: copilot
    target: triggering
    pull-request-repo: zylxjtu/kubernetes
    allowed-pull-request-repos:
      - zylxjtu/windows-testing
      - zylxjtu/test-infra
      - zylxjtu/cluster-api-provider-azure
    github-token: ${{ secrets.GH_AW_AGENT_TOKEN }}
  add-comment:
    max: 1
---

# Hand off fix to Copilot coding agent

Read issue #${{ github.event.issue.number }}. Pick the fork that matches its "Owning repo":
`kubernetes/kubernetes` → `zylxjtu/kubernetes`, `kubernetes-sigs/windows-testing` → `zylxjtu/windows-testing`,
`kubernetes/test-infra` → `zylxjtu/test-infra`, `kubernetes-sigs/cluster-api-provider-azure` → `zylxjtu/cluster-api-provider-azure`.
If the owning repo is not one of these, add a comment explaining why and stop.

Assign the issue to Copilot with that pull-request repository and these instructions:
make the smallest fix supported by the issue evidence; do not skip, weaken, or retag tests; run the
relevant unit tests and `gofmt`; in the draft PR body include the failing TestGrid/Prow links, root cause,
change summary, checks actually run, and state that Windows e2e verification on Prow is still required.
