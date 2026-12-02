# sigwindows-ci-triage

Watches the [sig-windows-signal](https://testgrid.k8s.io/sig-windows-signal) TestGrid
dashboard, finds root causes of new failures, and hands approved fixes to the Copilot coding
agent. The coding agent opens draft pull requests in a fork.

The workflows run with
[GitHub Agentic Workflows (gh-aw)](https://github.com/github/gh-aw). Their investigation prompt
is adapted from the [CI Doctor](https://github.com/githubnext/agentics/blob/main/workflows/ci-doctor.md)
sample.

> **Status:** both workflows run in **staged mode**. They only preview issues, comments, labels,
> and agent assignments in the run summary. Nothing is written to GitHub.

## How it works

| Step | Trigger | What happens |
|---|---|---|
| Triage ([`sigwin-ci-triage.md`](.github/workflows/sigwin-ci-triage.md)) | Daily around 14:00 UTC, or manual | Copilot reads TestGrid, Prow, and GCS artifacts plus Kubernetes source. It opens one `sigwin-ci` issue per new root cause, or comments on an existing issue. It labels each issue `fix-candidate`, `infra-flake`, or `needs-human`. |
| Approve | You | Add the `ready-for-fix` label to an issue whose diagnosis you agree with. |
| Fix ([`sigwin-ci-fix.md`](.github/workflows/sigwin-ci-fix.md)) | `ready-for-fix` label | Assigns the issue to the Copilot coding agent. The agent opens a draft PR in the fork of the owning repository: `zylxjtu/kubernetes`, `windows-testing`, `test-infra`, or `cluster-api-provider-azure`. |
| Submit | You | Review the draft PR, rebase the fix onto upstream, and open the upstream PR. Windows Prow presubmits verify it. |

Investigation guidance shared by the workflows lives in
[`.github/runbooks/sigwin-ci.md`](.github/runbooks/sigwin-ci.md).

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
   - Delete the `memory/default` branch. Staged runs still update repo memory, so without this the
     failures they already processed would never be filed.
3. **Enable fixes.** Do the same for `sigwin-ci-fix.md`. At first, add `ready-for-fix` only to
   high-confidence diagnoses.

### Changing a workflow

Edit the `.md` file, run `gh aw compile`, and commit the `.md` and the regenerated `.lock.yml`
together. Never edit `.lock.yml` files by hand.

## Labels

| Label | Meaning |
|---|---|
| `sigwin-ci` | Issue created by the triage workflow |
| `fix-candidate` | Diagnosis supports a code or config fix in a supported repository |
| `infra-flake` | Infrastructure or flaky failure; no code fix proposed |
| `needs-human` | Not enough evidence for a confident diagnosis |
| `ready-for-fix` | Human-approved; starts the fix workflow |

## Guardrails

- The agent job is read-only. Network access is limited to GitHub, TestGrid, GCS, and Prow.
  All writes go through gh-aw safe outputs, which are capped per run.
- Logs and artifacts are treated as untrusted input.
- Failures are not fixed by skipping or weakening tests. Infra and flaky failures get labels, not
  PRs.
- A human approves every fix and every upstream PR. Nothing is merged automatically.
- Linux checks on GitHub runners don't verify Windows behavior. Windows Prow jobs on the upstream
  PR do.
