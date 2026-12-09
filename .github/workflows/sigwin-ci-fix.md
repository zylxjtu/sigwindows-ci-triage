---
description: Hands an issue labeled ready-for-fix to the Copilot coding agent, which opens a draft PR in the matching fork.
on:
  issues:
    types: [labeled]
    names: [ready-for-fix]
permissions:
  contents: read
  issues: read
engine: copilot
timeout-minutes: 10
steps:
  - name: Sync fork base branches with upstream
    timeout-minutes: 5
    env:
      GH_TOKEN: ${{ secrets.GH_AW_AGENT_TOKEN }}
    run: >-
      python3 .github/scripts/sync_fork_bases.py
      zylxjtu/kubernetes zylxjtu/windows-testing zylxjtu/test-infra zylxjtu/cluster-api-provider-azure
      --skip-if-staged .github/workflows/sigwin-ci-fix.md
  # Started before the agent assigns Copilot, because GitHub holds workflow runs that Copilot triggers. The watcher
  # waits for Copilot's PR, then follows it through the upstream presubmits.
  - name: Start the upstream verification watcher
    timeout-minutes: 2
    env:
      GH_TOKEN: ${{ secrets.GH_AW_AGENT_TOKEN }}
    run: >-
      python3 .github/scripts/start_verify_watcher.py zylxjtu/kubernetes --wait-for-copilot 30
      --skip-if-staged .github/workflows/sigwin-ci-fix.md
safe-outputs:
  assign-to-agent:
    name: copilot
    # Copilot code review checks the fix with GPT models only, so the writer is Claude; prow_verify.py
    # keeps the same model (CODING_MODEL) for follow-up sessions.
    model: claude-sonnet-5.5
    target: triggering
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
  add-comment:
    pull-requests: false
    max: 1
---

# Hand off a fix to the Copilot coding agent

Read issue #${{ github.event.issue.number }}.

1. If Copilot is already assigned to the issue, add a comment saying a fix is already in progress and stop.
2. Pick the fork that matches the issue's owning repo:
   `kubernetes/kubernetes` → `zylxjtu/kubernetes`, `kubernetes-sigs/windows-testing` → `zylxjtu/windows-testing`,
   `kubernetes/test-infra` → `zylxjtu/test-infra`, `kubernetes-sigs/cluster-api-provider-azure` →
   `zylxjtu/cluster-api-provider-azure`. If the owning repo is not one of these, add a comment explaining why and stop.
3. If `/tmp/gh-aw/agent/sigwin/fork_bases.json` reports `error` for that fork, add a comment with the detail and
   stop: its base branch is not synced with upstream.
4. If `/tmp/gh-aw/agent/sigwin/fork_actions.json` reports `disabled` for that fork, add a comment and stop: GitHub
   turned Actions off on the fork, and Copilot's sessions run on Actions. Say to re-enable them at
   `https://github.com/{FORK}/actions`, then remove and add `ready-for-fix` again.
5. Otherwise assign the issue to Copilot with that fork as the pull-request repository. The fix instructions are
   configured in the workflow.
