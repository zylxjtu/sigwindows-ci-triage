# Why gh-aw

This project runs on [GitHub Agentic Workflows](https://github.com/github/gh-aw) (gh-aw). It gives an AI agent a
safe, hosted way to run on a schedule and act on GitHub, and it hands work straight to the Copilot coding agent. That
let the project skip running a service and focus on the SIG Windows logic.

## What it provides here

| Benefit | How this project uses it |
|---|---|
| **No infrastructure** | Runs on GitHub Actions: schedule, run history, logs, secrets, and environments come with it, and the repository is public, so runner minutes are free. State lives in GitHub issues plus a `memory/` branch; there is no database or server. |
| **The agent can't write directly** | The agent job is read-only. Its requested actions (safe outputs) pass through a threat-detection job, then a separate job applies them within configured limits: at most 5 issues and 5 Copilot assignments per run, triage labels from an allow-list, `required-labels` and title-prefix checks, reopening by status only (`body: false`), and unassigning only `copilot-swe-agent[bot]`. A malicious log line can't make it push code or edit arbitrary issues. |
| **Sandbox** | A network firewall with a domain allow-list (TestGrid, GCS, Prow, raw GitHub) and a shell allow-list (`curl`, `jq`, `grep`, …). Logs and JUnit text are treated as untrusted input. |
| **Staged mode** | Four full previews showed exactly what the agent would file and assign, writing nothing, before triage went live. |
| **Handoff to the Copilot coding agent** | `assign-to-agent` with a per-fork `pull-request-repo`, `base-branch: sigwin-ci-base`, a pinned model (`claude-sonnet-5.5`), custom instructions, and a label check at assignment time. This bridge from triage to fix is what the alternatives lacked. |
| **Fixed steps before the agent** | The collector, fork sync, and watcher start run as ordinary steps before the agent, so it starts from curated evidence (signatures, test keys, upstream PRs) instead of crawling. |
| **Reviewable config** | Prompts are Markdown compiled into a lock file with pinned action SHAs, so changes show up as normal diffs. The engine and model can be switched (Copilot, Claude, Codex, or models routed through Azure) without rewriting the workflows. |
| **Run artifacts** | Every run keeps the agent's session events, requested actions, token usage, and AI credits. The staged previews were measured this way: source files read, and 30–68 AI credits per run. |

## What it doesn't cover

- **Verification loop.** gh-aw has nothing for "push to an upstream draft, wait for Prow, judge the result, send
  feedback". That's [`prow_verify.py`](../.github/scripts/prow_verify.py) in a plain Actions workflow in the fork.
- **Status page.** [`sigwin_status.py`](../.github/scripts/sigwin_status.py) also runs in a plain workflow.
- **Copilot-triggered runs.** GitHub holds runs that Copilot triggers until a human approves them, so the triage and
  fix workflows start the verification watcher themselves, before they assign Copilot.
- **Rules in the prompt aren't enforced.** The merge, skip, and investigation-depth rules depend on the agent
  following them. What can be computed moved into code: test keys, the upstream PR lookup, and closed-issue matching.
- **Quirks.**
  - Issue body edits are allowed unless explicitly turned off.
  - Exact-title deduplication never fired, because the agent words titles differently each run.
  - The agent's shell has no Python.
  - Runs have a 45-minute limit.
  - Lock files must be recompiled after every prompt change.
  - gh-aw is still moving quickly (v1.2.2 here).
- **Lock-in.** It ties the project to GitHub and Copilot billing.

## Alternatives considered

| Option | Why not |
|---|---|
| Copilot automations (Agents tab) | Private and internal repositories only, and limited to one repository, so they can't open PRs in public forks. |
| OpenHands | A good agent and sandbox, but scheduling, state, and publishing would have to be hosted and built here. |
| HolmesGPT, Sippy, Kettle | Need BigQuery, Postgres, or Redis, or bring many dependencies. Ideas borrowed only. |
| A custom service | Full control, but everything is built and run here. Revisit only if gh-aw's limits become blockers. |

## In short

gh-aw is the orchestration and guardrail layer. The parts specific to SIG Windows, where correctness matters most,
are this repository's own scripts: the [evidence collector](../.github/scripts/collect_sigwin_failures.py),
[upstream verification](../.github/scripts/prow_verify.py), and the [status page](../.github/scripts/sigwin_status.py).
See [design.md](design.md) for the full design.
