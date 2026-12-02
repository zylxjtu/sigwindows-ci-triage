---
description: Daily triage of SIG Windows TestGrid failures. Files one evidence-backed issue per root cause.
on:
  schedule: daily around 14:00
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
imports:
  - ../runbooks/sigwin-ci.md
steps:
  - name: Snapshot TestGrid summary
    run: |
      mkdir -p /tmp/gh-aw/agent
      curl -fsS https://testgrid.k8s.io/sig-windows-signal/summary -o /tmp/gh-aw/agent/summary.json
safe-outputs:
  staged: true  # Preview only. Remove to let the workflow write to GitHub.
  create-issue:
    title-prefix: "[sigwin-ci] "
    labels: [sigwin-ci]
    max: 5
    deduplicate-by-title: true
  add-comment:
    target: "*"
    max: 10
  add-labels:
    allowed: [fix-candidate, infra-flake, needs-human]
    target: "*"
    max: 10
---

# SIG Windows CI triage

Use the runbook above. The TestGrid snapshot is in `/tmp/gh-aw/agent/summary.json`.

1. Read repo memory `last_triaged.json` (tab → build ID). Select failing or flaky tabs whose latest
   failing build is newer than the stored one. If none, call `noop` and stop.
2. For each selected failure, search for an existing report of the same root cause:
   open `sigwin-ci` issues in this repository, and open issues in `kubernetes/kubernetes` labeled
   `sig/windows` with `kind/failing-test` or `kind/flake`. Also check `linked_bugs` in the summary.
3. Investigate new failures per the runbook. Group tests that share one root cause.
4. Report:
   - Existing local issue: add one comment with the new build link and any new evidence.
   - Existing upstream issue only: create a local issue that links it; do not duplicate its analysis.
   - Otherwise: create one issue with Summary, Affected tabs and builds (Prow links), Classification,
     Confidence, Evidence (short excerpts with artifact URLs), Owning repo, Proposed fix, and
     Verification needed.
   - Add `fix-candidate` only when confidence is high or medium, the cause is a code or config change,
     and the owning repo is one of the four in the runbook. Add `infra-flake` for infrastructure or
     flaky failures, and `needs-human` when evidence is insufficient.
5. Update `last_triaged.json` with the builds you processed.
