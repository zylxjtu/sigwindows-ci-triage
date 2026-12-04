# sigwindows-ci-triage

Watches the [sig-windows-signal](https://testgrid.k8s.io/sig-windows-signal) TestGrid
dashboard, finds root causes of new failures, and hands approved fixes to the Copilot coding
agent. The coding agent opens draft pull requests in a fork.

The workflows run with
[GitHub Agentic Workflows (gh-aw)](https://github.com/github/gh-aw). Their investigation prompt
is adapted from the [CI Doctor](https://github.com/githubnext/agentics/blob/main/workflows/ci-doctor.md)
sample. See [docs/design.md](docs/design.md) for the design and the reasoning behind it, and [TODO.md](TODO.md) for
remaining and planned work.

> **Status:** both workflows run in **staged mode**. They only preview issues, comments, labels,
> and agent assignments in the run summary. Nothing is written to GitHub.

## How it works

| Step | Trigger | What happens |
|---|---|---|
| Triage ([`sigwin-ci-triage.md`](.github/workflows/sigwin-ci-triage.md)) | Daily at 15:07 UTC (7:07 AM PST, 8:07 AM PDT), or manual | A deterministic collector step gathers evidence for each tab whose latest finished build failed (see [Evidence collector](#evidence-collector)). Copilot starts from that evidence, digs deeper into Prow/GCS artifacts and Kubernetes source when needed, and opens one `sigwin-ci` issue per new root cause or comments on an existing one. It labels each issue `fix-candidate`, `infra-flake`, or `needs-human`. |
| Approve | You | Add the `ready-for-fix` label to an issue whose diagnosis you agree with. |
| Fix ([`sigwin-ci-fix.md`](.github/workflows/sigwin-ci-fix.md)) | `ready-for-fix` label | Assigns the issue to the Copilot coding agent. The agent opens a draft PR in the fork of the owning repository: `zylxjtu/kubernetes`, `windows-testing`, `test-infra`, or `cluster-api-provider-azure`. |
| Submit | You | Review the draft PR, rebase the fix onto upstream, and open the upstream PR. Windows Prow presubmits verify it. |

Investigation guidance shared by the workflows lives in
[`.github/runbooks/sigwin-ci.md`](.github/runbooks/sigwin-ci.md).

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

It then groups failures across tabs by a normalized error signature, matches signatures to open
`sigwin-ci` issues (via `sigwin-sig:` tokens in issue bodies and comments), and lists open
`kubernetes/kubernetes` `sig/windows` failing-test and flake issues. Results go to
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

## Setup

1. Create the required secrets. Use fine-grained PATs owned by your user account.

   | Secret | Used by | PAT permissions |
   |---|---|---|
   | `COPILOT_GITHUB_TOKEN` | Both workflows (model access) | Account permission **Copilot Requests: Read**. [Prefilled form](https://github.com/settings/personal-access-tokens/new?name=COPILOT_GITHUB_TOKEN&description=GitHub+Agentic+Workflows+-+Copilot+engine+authentication&user_copilot_requests=read). |
   | `GH_AW_AGENT_TOKEN` | Fix workflow (coding agent assignment) | Repository access to this repo and the four forks. Metadata **read**. Actions, contents, issues, and pull requests **read and write**. |

   Each command prompts for the token without echoing it:

   ```bash
   gh secret set COPILOT_GITHUB_TOKEN --repo zylxjtu/sigwindows-ci-triage
   gh secret set GH_AW_AGENT_TOKEN --repo zylxjtu/sigwindows-ci-triage
   ```

2. Before using the fix workflow, check that the Copilot coding agent can build in each fork it
   will use. If Kubernetes needs a toolchain setup, add `.github/workflows/copilot-setup-steps.yml`
   to that fork.

## Operating

```bash
gh aw run sigwin-ci-triage      # Run triage now
gh aw status                    # Workflow state
gh aw logs sigwin-ci-triage     # Download recent run logs
gh aw audit <run-id>            # Detailed report for one run
```

### Rollout

1. **Preview.** Run triage manually a few times. Check the staged previews in each run summary.
2. **Go live with triage.**
   - Remove `staged: true` from `sigwin-ci-triage.md`, run `gh aw compile`, and commit both files.
   - Delete the `memory/sigwin-ci-triage` branch. Staged runs still update repo memory, so without this
     the failures they already processed would never be filed:
     `gh api -X DELETE repos/zylxjtu/sigwindows-ci-triage/git/refs/heads/memory/sigwin-ci-triage`
3. **Enable fixes.** Do the same for `sigwin-ci-fix.md`. At first, add `ready-for-fix` only to
   high-confidence diagnoses.

### Changing a workflow

Edit the `.md` file, run `gh aw compile`, and commit the `.md` and the regenerated `.lock.yml`
together. Never edit `.lock.yml` files by hand. Changes to the collector script or runbook take
effect without recompiling.

## Labels

| Label | Meaning |
|---|---|
| `sigwin-ci` | Issue created by the triage workflow |
| `fix-candidate` | Product bug, test bug, or CI/job config, at medium or high confidence, in a supported repository, confirmed by reading the cited source |
| `infra-flake` | Infrastructure or flaky failure; no code fix proposed |
| `needs-human` | Anything else: unknown cause, low confidence, another owning repository, or missing evidence |
| `ready-for-fix` | Human-approved; starts the fix workflow |
| `triage-pinned` | Human-set triage label; the workflow comments but never relabels |

Every triage issue has exactly one of `fix-candidate`, `infra-flake`, or `needs-human`. When a later run's
evidence changes the classification, the agent swaps the label and explains why in a comment. It can only add
or remove those three labels, only on issues labeled `sigwin-ci`, and never on issues labeled `triage-pinned`.
To keep your own classification, set the label you want and add `triage-pinned`.

## Guardrails

- The agent job is read-only. Network access is limited to GitHub, TestGrid, GCS, and Prow.
  All writes go through gh-aw safe outputs, which are capped per run.
- Logs and artifacts are treated as untrusted input.
- Failures are not fixed by skipping or weakening tests. Infra and flaky failures get labels, not
  PRs.
- A human approves every fix and every upstream PR. Nothing is merged automatically.
- Linux checks on GitHub runners don't verify Windows behavior. Windows Prow jobs on the upstream
  PR do.
