#!/usr/bin/env python3
"""Rewrite one pinned issue with the state of the SIG Windows CI automation.

The issue shows what needs the owner, every open sigwin-ci issue with its Copilot fix, verification phase, and
upstream draft, issues closed recently, and the latest triage, fix, and verification runs. It is rewritten after
each triage or fix workflow run (sigwin-status.yml) and after each verification pass that changed something
(prow_verify.py). Editing an issue body notifies nobody, so this is a page to look at, not an alert.
"""

import argparse
import base64
import datetime
import json
import os
import re
import urllib.parse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prow_verify as pv  # noqa: E402

STATUS_LABEL = "sigwin-status"
MEMORY_BRANCH = "memory/sigwin-ci-triage"
TITLE = "SIG Windows CI status"
MARKER = "<!-- sigwin-status -->"
FORKS = ["zylxjtu/kubernetes", "zylxjtu/windows-testing", "zylxjtu/test-infra", "zylxjtu/cluster-api-provider-azure"]
TRIAGE_LABELS = ["fix-candidate", "upstream-fix", "needs-human", "infra-flake"]
RECENT_DAYS = 7
MAX_BODY = 60000
PHASES = {
    "pushed": "🔄 pushed", "testing": "🔄 testing", "fixing": "🔧 Copilot fixing", "reviewing": "🔍 in review",
    "addressing-review": "🔍 Copilot addressing review", "queued": "⏳ queued", "passed": "✅ passed",
    "needs-human": "⛔ needs you", "upstream-closed": "⏹ draft closed", "no-issue": "➖ no linked issue",
    "no-presubmit": "➖ no presubmit",
}
# start_verify_watcher.py's warning when GitHub has turned Actions off on a fork. No API shows that switch.
DISABLED_RE = re.compile(r"Couldn't start the verification watcher in (\S+): HTTP 422: .*disabled", re.I)
CONCLUSIONS = {"success": "✅", "failure": "❌", "cancelled": "⏹", "skipped": "➖", "timed_out": "⌛",
               "action_required": "⏸"}


def when(text):
    return text[5:16].replace("T", " ") if text else "–"


def short(text, n=60):
    return text if len(text) <= n else text[: n - 1] + "…"


def workflow_runs(gh, repo, workflow, n):
    # The fix workflow starts on every label change and skips all but ready-for-fix; those runs are noise.
    runs = gh.get(f"/repos/{repo}/actions/workflows/{workflow}/runs?per_page={n * 5}").get("workflow_runs", [])
    return [r for r in runs if r.get("conclusion") != "skipped"][:n]


def fork_prs(gh, fork, issue_repo, upstream):
    """Copilot PRs into sigwin-ci-base, newest first, with their linked issue and verification state."""
    owner, name = fork.split("/")
    data = gh.graphql(
        "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){pullRequests(first:50,"
        "baseRefName:\"sigwin-ci-base\",orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number title state url "
        "updatedAt headRefName closingIssuesReferences(first:5){nodes{number repository{nameWithOwner}}}}}}}",
        owner=owner, name=name,
    )
    out = []
    for p in ((data.get("repository") or {}).get("pullRequests") or {}).get("nodes") or []:
        if not p["headRefName"].startswith("copilot/"):
            continue
        issues = [i["number"] for i in p["closingIssuesReferences"]["nodes"]
                  if i["repository"]["nameWithOwner"] == issue_repo]
        comments = gh.get_all(f"/repos/{fork}/issues/{p['number']}/comments")
        state = pv.parse_marker(comments, owner)
        draft = None
        if state.get("upstream"):
            d = gh.get(f"/repos/{upstream}/pulls/{state['upstream']}")
            draft = {"number": d["number"], "url": d["html_url"], "open": d["state"] == "open",
                     "merged": bool(d.get("merged_at"))}
        out.append({"fork": fork, "number": p["number"], "title": p["title"], "state": p["state"], "url": p["url"],
                    "updated": p["updatedAt"], "issues": issues, "phase": state.get("phase"),
                    "round": state.get("round"), "draft": draft})
    return out


def disabled_forks(gh, issue_repo, runs):
    """Forks whose Actions GitHub turned off: the latest triage or fix run couldn't start the watcher there, and no
    run has started in the fork since. Returns {fork: when it was seen}."""
    found = {}
    for label in ("Triage", "Fix"):
        latest = (runs.get(label) or [None])[0]
        if not latest:
            continue
        for job in gh.get(f"/repos/{issue_repo}/actions/runs/{latest['id']}/jobs?per_page=50").get("jobs", []):
            for a in gh.get(f"{job['check_run_url']}/annotations") or []:
                m = DISABLED_RE.search(a.get("message") or "")
                if m and latest["created_at"] > found.get(m.group(1), ""):
                    found[m.group(1)] = latest["created_at"]
    out = {}
    for fork, seen in found.items():
        newest = gh.get(f"/repos/{fork}/actions/runs?per_page=1").get("workflow_runs") or [{}]
        if (newest[0].get("created_at") or "") <= seen:
            out[fork] = seen
    return out


def ci_summary(gh, issue_repo):
    """The CI health table the latest triage run saved in repo memory, or None before the first run."""
    path = f"/repos/{issue_repo}/contents/{pv.collector.SUMMARY_FILE}?ref={urllib.parse.quote(MEMORY_BRANCH, safe='')}"
    try:
        content = gh.get(path)["content"]
    except pv.GitHubError as e:
        if e.status == 404:
            return None
        raise
    return json.loads(base64.b64decode(content))


def collect(gh, issue_repo, upstream, forks, now):
    errors = []
    try:
        summary = ci_summary(gh, issue_repo)
    except (pv.GitHubError, ValueError, KeyError) as e:
        summary = None
        errors.append(f"CI summary: {e}")
    open_issues = [i for i in gh.get_all(f"/repos/{issue_repo}/issues?state=open&labels=sigwin-ci")
                   if "pull_request" not in i]
    since = (now - datetime.timedelta(days=RECENT_DAYS)).isoformat(timespec="seconds").replace("+00:00", "Z")
    closed = [i for i in gh.get_all(f"/repos/{issue_repo}/issues?state=closed&labels=sigwin-ci&since={since}")
              if "pull_request" not in i and (i.get("closed_at") or "") >= since]
    prs = []
    for fork in forks:
        try:
            prs += fork_prs(gh, fork, issue_repo, upstream)
        except pv.GitHubError as e:
            errors.append(f"{fork}: {e}")
    runs = {}
    for label, repo, workflow, n in (("Triage", issue_repo, "sigwin-ci-triage.lock.yml", 5),
                                     ("Fix", issue_repo, "sigwin-ci-fix.lock.yml", 3),
                                     ("Verify", forks[0], "sigwin-prow-verify.yml", 3)):
        try:
            runs[label] = workflow_runs(gh, repo, workflow, n)
        except pv.GitHubError as e:
            runs[label] = []
            errors.append(f"{label} runs: {e}")
    try:
        disabled = disabled_forks(gh, issue_repo, runs)
    except pv.GitHubError as e:
        disabled = {}
        errors.append(f"fork Actions check: {e}")
    return {"open": open_issues, "closed": closed, "prs": prs, "runs": runs, "errors": errors, "disabled": disabled,
            "summary": summary}


def triage_label(issue):
    names = [l["name"] for l in issue.get("labels", [])]
    label = next((f"`{l}`" for l in TRIAGE_LABELS if l in names), "–")
    extra = [f"`{l}`" for l in ("ready-for-fix", "triage-pinned") if l in names]
    return " ".join([label, *extra])


def pr_cells(pr):
    if not pr:
        return "–", "–", "–"
    state = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}[pr["state"]]
    fork_cell = f"[{pr['fork'].split('/')[1]}#{pr['number']}]({pr['url']}) ({state})"
    phase = PHASES.get(pr["phase"], pr["phase"] or "–")
    if pr["round"] and pr["phase"] not in (None, "no-issue", "no-presubmit"):
        phase += f", round {pr['round']}"
    d = pr["draft"]
    draft = "–"
    if d:
        draft = f"[#{d['number']}]({d['url']}) ({'merged' if d['merged'] else 'open' if d['open'] else 'closed'})"
    return fork_cell, phase, draft


def needs_you(data):
    out = [f"Actions are turned off on [{fork}](https://github.com/{fork}/actions) (seen {when(seen)} UTC): GitHub "
           "disabled them on the fork, though the API still says enabled. Copilot fixes, code review, and verification "
           "can't run there until you re-enable them on that page."
           for fork, seen in sorted(data.get("disabled", {}).items())]
    for pr in data["prs"]:
        d, ref = pr["draft"], f"[{pr['fork'].split('/')[1]}#{pr['number']}]({pr['url']})"
        if pr["phase"] == "passed" and d and d["open"]:
            out.append(f"Hand off upstream draft [#{d['number']}]({d['url']}): verification passed on {ref}.")
        elif pr["phase"] == "needs-human" and pr["state"] == "OPEN":
            out.append(f"Verification stopped on {ref}; its comments say why.")
        elif pr["phase"] == "passed" and d and pr["state"] == "OPEN":
            out.append(f"Close {ref}: its upstream draft [#{d['number']}]({d['url']}) is "
                       f"{'merged' if d['merged'] else 'closed'}.")
    human = [i for i in data["open"] if any(l["name"] == "needs-human" for l in i.get("labels", []))]
    if human:
        out.append(f"{len(human)} issues labeled `needs-human`: "
                   + ", ".join(f"[#{i['number']}]({i['html_url']})" for i in human)
                   + ". Add `ready-for-fix` to send one to Copilot.")
    latest = (data["runs"].get("Triage") or [None])[0]
    if latest and latest.get("conclusion") not in (None, "success"):
        out.append(f"The latest triage run [{latest['id']}]({latest['html_url']}) ended `{latest['conclusion']}`.")
    return out


def ci_health(summary):
    """The triage collector's per-tab table, as of the run that saved it."""
    if not summary:
        return ["## CI health", "", "No triage run has saved a CI summary yet.", ""]
    lines = pv.collector.render_summary(summary["tabs"], summary["clusters"])
    end = lines.index("", 2)
    run = f"[triage run]({summary['run_url']})" if summary.get("run_url") else "the latest triage run"
    return ["## CI health", "", f"As of {run} at {when(summary['generated_at'])} UTC. "
            "*New* and *triaged earlier* are relative to that run.", "", f"**{lines[0].removeprefix('### ')}**", "",
            *lines[2:end], "", "<details><summary>Columns</summary>", "", *lines[end + 1:], "", "</details>", ""]


def render(data, now):
    by_issue = {}
    for pr in data["prs"]:
        for n in pr["issues"]:
            by_issue.setdefault(n, pr)  # newest first, so the first PR per issue is the latest
    lines = [MARKER, f"Updated {now.strftime('%Y-%m-%d %H:%M')} UTC. Rewritten after each triage, fix, and "
                     "verification run; edits don't notify anyone.", ""]
    todo = needs_you(data)
    lines += ["## Needs you", "", *([f"- {t}" for t in todo] or ["Nothing."]), ""]
    lines += ci_health(data.get("summary"))
    lines += [f"## Open issues ({len(data['open'])})", "",
              "| Issue | Label | Copilot | Fork PR | Verification | Upstream draft | Updated |", "|---|---|---|---|---|---|---|"]
    for i in sorted(data["open"], key=lambda i: i["number"]):
        copilot = "✔" if any("copilot" in (a.get("login") or "").lower() for a in i.get("assignees") or []) else "–"
        fork_cell, phase, draft = pr_cells(by_issue.get(i["number"]))
        title = short(i["title"].removeprefix("[sigwin-ci] ")).replace("|", "\\|")
        lines.append(f"| [#{i['number']}]({i['html_url']}) {title} | {triage_label(i)} | {copilot} | {fork_cell} "
                     f"| {phase} | {draft} | {when(i['updated_at'])} |")
    lines.append("")
    if data["closed"]:
        lines += [f"## Closed in the last {RECENT_DAYS} days", ""]
        lines += [f"- [#{i['number']}]({i['html_url']}) {short(i['title'].removeprefix('[sigwin-ci] '), 90)}: "
                  f"{(i.get('state_reason') or 'completed').replace('_', ' ')}, {when(i['closed_at'])}"
                  for i in sorted(data["closed"], key=lambda i: i["closed_at"], reverse=True)]
        lines.append("")
    lines += ["## Recent runs", "", "| Workflow | Started (UTC) | Trigger | Result |", "|---|---|---|---|"]
    for label, runs in data["runs"].items():
        for r in runs:
            result = CONCLUSIONS.get(r.get("conclusion"), "🔄") + " " + (r.get("conclusion") or r["status"])
            lines.append(f"| {label} | [{when(r['created_at'])}]({r['html_url']}) | {r['event']} | {result} |")
    lines.append("")
    lines.append("Triage has no GitHub schedule; an external scheduler or a person dispatches it.")
    if data["errors"]:
        lines += ["", "Couldn't read: " + "; ".join(data["errors"][:5])]
    body = "\n".join(lines)
    return body if len(body) <= MAX_BODY else body[:MAX_BODY] + "\n…[truncated]"


def status_issue(gh, issue_repo):
    found = gh.get(f"/repos/{issue_repo}/issues?state=open&labels={STATUS_LABEL}&per_page=5")
    return next((i for i in found if MARKER in (i.get("body") or "")), None)


def refresh(gh, issue_repo, upstream="kubernetes/kubernetes", forks=FORKS, log=print):
    now = datetime.datetime.now(datetime.timezone.utc)
    body = render(collect(gh, issue_repo, upstream, forks, now), now)
    issue = status_issue(gh, issue_repo)
    if issue:
        gh.write("PATCH", f"/repos/{issue_repo}/issues/{issue['number']}", {"body": body})
        log(f"Updated {issue['html_url']}")
    else:
        created = gh.write("POST", f"/repos/{issue_repo}/issues",
                           {"title": TITLE, "body": body, "labels": [STATUS_LABEL]},
                           fake={"html_url": "(dry-run)"})
        log(f"Created {created['html_url']}")
    return body


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--issue-repo", default=os.environ.get("GITHUB_REPOSITORY", "zylxjtu/sigwindows-ci-triage"))
    p.add_argument("--dry-run", action="store_true", help="print the body instead of writing it")
    args = p.parse_args()
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    gh = pv.GitHub(token, dry_run=args.dry_run)
    body = refresh(gh, args.issue_repo)
    if args.dry_run:
        print(body)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(body.replace(MARKER, "") + "\n")


if __name__ == "__main__":
    main()
