#!/usr/bin/env python3
"""Verify Copilot fix PRs in the fork with the upstream SIG Windows presubmits.

Each run looks at the open Copilot PRs in the fork that target sigwin-ci-base. When a PR has new code, it
squashes the change into one commit on sigwin-verify/pr-N, keeps one draft PR open for that branch upstream,
and asks Prow to run the presubmits that match the TestGrid tabs of the PR's issue. When the jobs finish, it
reports on the fork PR. A round passes when the issue's target failures are gone and nothing new fails; tests
that also fail in the latest periodic build don't count against it, because other issues own them. A pass is
labeled prow-verified, and target or new failures go back to Copilot, up to MAX_ROUNDS rounds, after which the PR
is labeled needs-human.

Before each Prow round, while REVIEW_ROUNDS last, Copilot code review checks the new code; its comments go back to
Copilot first. Feedback reaches Copilot as an agent task on the PR's branch, so follow-up sessions keep
CODING_MODEL instead of the Auto model an @copilot comment would get.

The state of each PR lives in a hidden marker in the last status comment this script posted there, so every
run resumes where the previous one stopped.
"""

import argparse
import datetime
import http.client
import json
import os
import re
import sys
import tempfile
import time
import traceback
import types
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect_sigwin_failures as collector  # noqa: E402

GITHUB_API = "https://api.github.com"
PROW_VIEW = "https://prow.k8s.io/view/gs/"
BASE_BRANCH = "sigwin-ci-base"
VERIFY_PREFIX = "sigwin-verify/pr-"
MAX_ROUNDS = 3
MAX_OPEN = 5
ANY_FILES_LABEL = "verify-any-files"
# Go files here are tools and scripts that CI runs, or code that isn't ours to change.
GUARDED_PREFIXES = (".github/", "build/", "cluster/", "hack/", "third_party/", "vendor/")
MAX_COMPARE_FILES = 300  # the compare API lists at most this many files
FORK_TITLE_PREFIX = "[fork] "
# Unit jobs report one JUnit case per package; its text names each failing test. Read it whole, so no name is lost.
MAX_VERIFY_TEXT = 1 << 20
FAIL_LINE_RE = re.compile(r"^\s*--- FAIL: (Test[^\s/]+)", re.M)
OUTPUT_LINE_RE = re.compile(r"^\s*(?:=== (?:RUN|CONT|PAUSE|NAME)|--- (?:FAIL|PASS|SKIP)):?\s+(\S+)")
TITLE_PREFIX_RE = re.compile(r"^(\s*\[(?:WIP|fork)\]\s*)+", re.I)
RETEST_LIMIT = 1
STUCK_HOURS = 6
READ_GRACE_HOURS = 2
FEEDBACK_HOURS = 3
HEAD_WAIT_SECONDS = 60
# Copilot code review checks each new version of the fix before its Prow round, up to this many times per PR. The
# Balanced effort runs only GPT models, so it shares none with the Claude model that writes the fix.
REVIEW_ROUNDS = 3
REVIEW_EFFORT = "balanced"
REVIEWER = "copilot-pull-request-reviewer[bot]"
REVIEW_WAIT_MINUTES = 30
MAX_REVIEW_COMMENT = 1500
# Follow-up sessions start as agent tasks on the PR's branch, which take a model; an @copilot comment posted through
# the API always runs on Auto.
CODING_MODEL = "claude-sonnet-5.5"
AGENT_RUN_PATH = "dynamic/copilot-swe-agent/"
TASK_DONE_STATES = {"completed", "failed", "idle", "waiting_for_user", "timed_out", "cancelled"}
MAX_PROMPT = 30000
# Phases where the next step needs no human: the run keeps checking instead of relying on scheduled runs, which
# GitHub can delay by hours.
WAITING_PHASES = {"pushed", "testing", "fixing", "reviewing", "addressing-review"}
# Slack between starting a watcher and the run's creation time, when matching Copilot PRs opened after it.
PR_WAIT_SLACK = datetime.timedelta(minutes=2)
MAX_DETAILED = 8
MAX_COMMENT = 60000
MAX_SUBJECT = 72
DONE_STATES = {"success", "failure", "error"}
STOP_PHASES = {"needs-human", "upstream-closed"}
MARKER_RE = re.compile(r"<!-- sigwin-verify (\{.*?\}) -->", re.S)
TAB_RE = re.compile(r"testgrid\.k8s\.io/[\w-]+#([\w.-]+)")


class GitHubError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class GitHub:
    """Minimal REST and GraphQL client. In dry-run mode, writes are logged instead of sent."""

    def __init__(self, token, dry_run=False, log=print):
        self.token, self.dry_run, self.log = token, dry_run, log

    def request(self, method, path, body=None):
        url = path if path.startswith("https://") else f"{GITHUB_API}{path}"
        # The Copilot code review and agent task endpoints exist only in the newer API version.
        newer = path.startswith("/agents/") or path.endswith("/copilot-code-review")
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10" if newer else "2022-11-28",
            "User-Agent": "sigwindows-ci-triage-verify",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise GitHubError(f"{method} {path}: HTTP {e.code}: {detail}", e.code) from e
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise GitHubError(f"{method} {path}: {e}") from e
        try:
            return json.loads(raw) if raw else None
        except json.JSONDecodeError as e:
            raise GitHubError(f"{method} {path}: invalid JSON: {e}") from e

    def get(self, path):
        return self.request("GET", path)

    def get_all(self, path):
        sep = "&" if "?" in path else "?"
        items, page = [], 1
        while True:
            batch = self.get(f"{path}{sep}per_page=100&page={page}")
            items.extend(batch)
            if len(batch) < 100:
                return items
            page += 1

    def write(self, method, path, body=None, fake=None):
        if self.dry_run:
            self.log(f"[dry-run] {method} {path} {json.dumps(body)[:300] if body else ''}")
            return fake if fake is not None else {}
        return self.request(method, path, body)

    def graphql(self, query, **variables):
        data = self.request("POST", "/graphql", {"query": query, "variables": variables})
        if data.get("errors"):
            raise GitHubError(f"GraphQL: {data['errors']}")
        return data["data"]


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def parse_marker(comments, author):
    """The state in the last marker the fork owner posted, or {}. Markers by anyone else are ignored."""
    state = {}
    for c in comments:
        if (c.get("user") or {}).get("login") != author:
            continue
        m = MARKER_RE.search(c.get("body") or "")
        if m:
            try:
                state = json.loads(m.group(1))
            except json.JSONDecodeError:
                pass
    return state


def render_marker(state):
    return f"<!-- sigwin-verify {json.dumps(state, sort_keys=True)} -->"


def issue_tabs(body):
    return list(dict.fromkeys(TAB_RE.findall(body or "")))


def issue_signatures(body):
    return set(collector.LOCAL_SIGNATURE_RE.findall(body or ""))


def jobs_for_tabs(tabs, mapping):
    """Presubmits for the tabs, in tab order, plus the tabs no presubmit covers."""
    jobs, unmapped = {}, []
    for tab in tabs:
        names = mapping.get(tab)
        if not names:
            unmapped.append(tab)
        for job in names or []:
            jobs.setdefault(job, []).append(tab)
    return jobs, unmapped


def gcs_from_target(url):
    """(bucket, path) of a Prow job page URL, or None."""
    if not (url or "").startswith(PROW_VIEW):
        return None
    bucket, _, base = url[len(PROW_VIEW):].strip("/").partition("/")
    return (bucket, base) if bucket and base else None


def job_results(statuses, requested):
    """The final status of each requested job, or None while it is pending or older than the request."""
    latest = {s["context"]: s for s in statuses}
    out = {}
    for job, since in requested.items():
        s = latest.get(job)
        done = s and s["state"] in DONE_STATES and s["updated_at"] >= since
        out[job] = s if done else None
    return out


def unverifiable_files(files):
    """Changed files that aren't plain Go source: anything else could run arbitrary code in CI."""
    risky = []
    for f in files:
        for path in (f.get("filename"), f.get("previous_filename")):
            if path and (not path.endswith(".go") or path.startswith(GUARDED_PREFIXES)) and path not in risky:
                risky.append(path)
    return risky


def fix_title(title):
    """Copilot's PR title without its "[WIP]" marker or our "[fork]" one: the title of the upstream draft."""
    return TITLE_PREFIX_RE.sub("", title or "").strip()


def test_excerpt(text, test):
    """The output lines of one test (and its subtests) from a package's failure text."""
    lines, keep = [], False
    for line in text.splitlines():
        m = OUTPUT_LINE_RE.match(line)
        if m:
            keep = m.group(1) == test or m.group(1).startswith(test + "/")
        if keep:
            lines.append(line)
    return collector.excerpt("\n".join(lines) if lines else text)


def failing_tests(f):
    """One entry per failing test. A package-level case (unit jobs) is split by its `--- FAIL:` lines; any other
    case, such as an e2e test, is one entry."""
    key = (f.get("classname", ""), f.get("name", ""))
    names = sorted(set(FAIL_LINE_RE.findall(f.get("text", ""))))
    if not names:
        return [((*key, None), f)]
    return [((*key, t), {**f, "test": t, "excerpt": test_excerpt(f["text"], t)}) for t in names]


def classify(pr_failures, periodic_failures, issue_sigs):
    """Split presubmit failures into the issue's targets, failures new with this change, and pre-existing ones,
    test by test.

    A target has one of the issue's signatures or is the same test as a periodic failure with one of them.
    A pre-existing failure is the same test failing in the latest periodic build of the job's tabs. Anything else,
    including another test in a package that already fails, is new.
    Returns the split and the targets that the change fixed."""
    periodic = dict(u for f in periodic_failures for u in failing_tests(f))
    targets = [k for f in periodic_failures if f.get("signature") in issue_sigs for k, _ in failing_tests(f)]
    # If one side's text names no tests, fall back to matching the whole case.
    same = lambda k, keys: k in keys or k[:2] + (None,) in keys
    split = {"target": [], "new": [], "pre-existing": []}
    failing = set()
    for f in pr_failures:
        for k, u in failing_tests(f):
            failing.add(k)
            if f.get("signature") in issue_sigs or same(k, targets):
                split["target"].append(u)
            elif same(k, periodic):
                split["pre-existing"].append(u)
            else:
                split["new"].append(u)
    fixed = [periodic[k] for k in targets if k not in failing and k[:2] + (None,) not in failing]
    return split, fixed


def ran_and_passed(key, passed, pr_failures):
    """Whether a target test ran in the presubmits without failing. Absence from the failures isn't enough: a job
    with a different focus or skip than the periodic one never runs the test at all.

    Its case passed, or, for a unit test in a package that failed because of another test, the package output shows
    it passing or skipping (a fix may skip a test on Windows)."""
    classname, name, test = key
    if (classname, name) in passed or (test and (classname, test) in passed):
        return True
    if not test:
        return False
    line = re.compile(rf"^\s*--- (?:PASS|SKIP): {re.escape(test)}\b", re.M)
    return any(f.get("classname", "") == classname and f.get("name", "") == name and line.search(f.get("text", ""))
               for f in pr_failures)


def coverage_gap(periodic, issue_sigs, passed, pr_failures):
    """Why the presubmits can't show the fix works, or None when every target of the issue ran and passed."""
    targets = {}
    for f in periodic:
        if f.get("signature") in issue_sigs:
            for k, t in failing_tests(f):
                targets.setdefault(k, t)
    if not targets:
        return ("The latest periodic build no longer shows this issue's failures, so the presubmits can't show that "
                "the fix works. Check whether the issue still applies.")
    missing = [t for k, t in targets.items() if not ran_and_passed(k, passed, pr_failures)]
    if not missing:
        return None
    shown = ", ".join(display(t) for t in missing[:10]) + (" and more" if len(missing) > 10 else "")
    return (f"The presubmits didn't run {shown}, so they can't show that the fix works. The job may focus or skip "
            "tests differently from the periodic one, or the change skips the test.")


def display(f):
    """`TestX` (pkg/kubelet) for a unit test, `name` (classname) for anything else."""
    if f.get("test"):
        package = re.sub(r"^\[[^\]]*\]\s*", "", f.get("classname", ""))
        package = f"{package}/{f.get('name', '')}".removeprefix("k8s.io/kubernetes/")
        return f"`{f['test']}` ({package})"
    return f"`{f['name']}`" + (f" ({f['classname']})" if f.get("classname") else "")


def presubmit_results(target_url):
    """Failed test cases of one Prow run, with the collector's location, signature, and excerpt, and the
    (classname, name) of every case that ran and passed."""
    info, passed = {"errors": [], "missing": []}, set()
    loc = gcs_from_target(target_url)
    if not loc:
        info["missing"].append(f"not a Prow job URL: {target_url}")
        return [], passed, info
    failures, info = junit_failures(*loc, info, passed)
    return failures, passed, info


def junit_failures(bucket, base, info, passed=None):
    _, failures = collector.collect_junit(info, bucket, base, max_text=MAX_VERIFY_TEXT, passed=passed)
    out = []
    for f in failures:
        location = collector.failure_location(f["text"])
        out.append({**f, "location": location, "signature": collector.signature(f["text"], location),
                    "excerpt": collector.excerpt(f["text"])})
    return out, info


def periodic_failures(tabs, dashboard):
    """Failures of the latest finished build of each tab, computed exactly as the triage collector does.

    Returns (failures, errors, notes). Errors mean the failure list may be incomplete; notes are informational."""
    failures, errors, notes = [], [], []
    try:
        summary = collector.fetch_json(f"{collector.TESTGRID}/{dashboard}/summary")
    except collector.FetchError as e:
        return [], [f"TestGrid summary: {e}"], []
    args = types.SimpleNamespace(dashboard=dashboard, lookback=10, max_failures=200)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / "tabs").mkdir()
        for tab in tabs:
            if tab not in summary:
                notes.append(f"{tab}: not on the {dashboard} dashboard")
                continue
            # The collector picks the latest finished build; its JUnit is read again whole, like the presubmit's.
            info = collector.collect_tab_safe(tab, summary[tab], args, None, out)
            errors.extend(f"{tab}: {e}" for e in info.get("errors", []))
            if info.get("result") != "failed" or not info.get("gcs_prefix"):
                continue
            bucket, _, prefix = info["gcs_prefix"].partition("/")
            found, jinfo = junit_failures(bucket, f"{prefix}/{info['latest_build']}", {"errors": [], "missing": []})
            failures.extend(found)
            errors.extend(f"{tab}: {e}" for e in jinfo["errors"] + jinfo["missing"])
    return failures, errors, notes


def commit_message(fork, n, files, tabs, dashboard, targets):
    """The upstream draft's commit message, filled in from facts only: the issue's failing tests, the changed files,
    and the TestGrid tabs. Kubernetes doesn't accept AI-written commit messages, and Copilot's are AI-written, so the
    author rewrites this one before review."""
    names = [t.get("test") or t.get("name", "") for t in targets]
    go_tests = [x for x in names if x.startswith("Test") and " " not in x]
    subject = ""
    if go_tests and len(go_tests) == len(names):
        subject = f"Fix {', '.join(go_tests)} on Windows"
        if len(subject) > MAX_SUBJECT and len(go_tests) > 1:
            subject = f"Fix {go_tests[0]} and {len(go_tests) - 1} more on Windows"
    if not subject or len(subject) > MAX_SUBJECT:
        dirs = sorted({os.path.dirname(f["filename"]) or "." for f in files})
        subject = (f"{dirs[0]}: fix Windows CI failure" if len(dirs) == 1
                   else f"Fix Windows CI failures in {len(dirs)} packages")
        if len(subject) > MAX_SUBJECT:
            subject = "Fix a SIG Windows CI failure"
    lines = [subject, "", "Changes:"]
    lines += [f"- {f['filename']} (+{f.get('additions', 0)} -{f.get('deletions', 0)})" for f in files[:20]]
    if len(files) > 20:
        lines.append(f"- and {len(files) - 20} more files")
    if targets:
        lines += ["", "Failing tests:", *(f"- {display(t).replace('`', '')}" for t in targets[:10])]
        if len(targets) > 10:
            lines.append(f"- and {len(targets) - 10} more")
    lines += ["", *(f"Failing in: https://testgrid.k8s.io/{dashboard}#{t}" for t in tabs),
              # Not "Fixes …#N": Prow flags issue-closing keywords in commit messages.
              f"Fork PR: {fork}#{n}", "",
              "Template message from the SIG Windows verification script; rewrite it before review."]
    return "\n".join(lines)


def upstream_body(fork, pr, issue_repo, issue, tabs, dashboard):
    tab_links = ", ".join(f"[{t}](https://testgrid.k8s.io/{dashboard}#{t})" for t in tabs)
    return "\n".join([
        "#### What type of PR is this?",
        "",
        "/kind failing-test",
        "/sig windows",
        "/hold",
        "/uncc",
        "",
        "#### What this PR does / why we need it:",
        "",
        "Automated draft that runs SIG Windows presubmits on a proposed fix for failing periodic jobs. "
        "Work in progress: no review needed yet.",
        "",
        f"- Failing jobs: {tab_links}",
        f"- Fix under development: https://github.com/{fork}/pull/{pr['number']}",
        f"- Tracking issue: https://github.com/{issue_repo}/issues/{issue['number']}",
        "",
        "This PR was written in part with the assistance of generative AI (GitHub Copilot coding agent).",
        "",
        "#### Which issue(s) this PR is related to:",
        "",
        "None upstream yet.",
        "",
        "#### Special notes for your reviewer:",
        "",
        "Opened by automation to run presubmits. Before asking for review, the author will review the change, "
        "rewrite the commit message, remove the `/uncc` line, and cancel the hold.",
        "",
        "#### Does this PR introduce a user-facing change?",
        "",
        "```release-note",
        "NONE",
        "```",
    ])


def failure_lines(failures, detailed=True):
    lines = []
    for i, f in enumerate(failures):
        name = display(f)
        link = f" · [{f['job']}]({f['prow']})" if f.get("job") else ""
        if detailed and i < MAX_DETAILED:
            lines += [f"- {name}{link}", "", "  ```", *("  " + l for l in f["excerpt"].splitlines()), "  ```"]
        else:
            lines.append(f"- {name}{link}")
    return lines


def dedupe(failures):
    seen, out = set(), []
    for f in failures:
        if display(f) not in seen:
            seen.add(display(f))
            out.append(f)
    return out


def still_red_detail(failed_jobs, pre_existing, fixed, links):
    """A pass whose Prow jobs are still red: say so plainly, so the ❌ upstream isn't mistaken for this change."""
    pre_existing = dedupe(pre_existing)
    jobs = ", ".join(f"`{j}`" for j in failed_jobs)
    shown = ", ".join(display(f) for f in pre_existing[:10]) + (f", and {len(pre_existing) - 10} more"
                                                                 if len(pre_existing) > 10 else "")
    fixed_text = f" Fixed: {', '.join(display(f) for f in fixed)}." if fixed else ""
    return (f"the fix holds.{fixed_text} {jobs} still {'fails' if len(failed_jobs) == 1 else 'fail'} (❌ upstream) "
            f"because of {len(pre_existing)} {'test that also fails' if len(pre_existing) == 1 else 'tests that also fail'} in the "
            f"latest periodic build, without this change: {shown}. This PR doesn't cause them; mention them in the "
            f"upstream PR description for reviewers. Runs: {links}.")


def feedback_body(rnd, upstream_url, split, fixed, notes):
    lines = [
        f"The SIG Windows presubmits on the upstream draft {upstream_url} still fail with this change "
        f"(round {rnd} of {MAX_ROUNDS}).",
        "",
    ]
    if split["target"]:
        lines += ["**Still failing** — the failures this PR is meant to fix:", "", *failure_lines(split["target"]), ""]
    if split["new"]:
        lines += ["**New failures** — not failing in the latest periodic build, so likely caused by this change:",
                  "", *failure_lines(split["new"]), ""]
    if split["pre-existing"]:
        lines += ["Also failing in the latest periodic build, so probably unrelated. Change them only if this PR "
                  "caused them:", "", *failure_lines(dedupe(split["pre-existing"]), detailed=False), ""]
    if fixed:
        lines += ["Fixed by this change: " + ", ".join(display(f) for f in fixed), ""]
    if notes:
        lines += ["Comparison notes: " + "; ".join(notes[:5]), ""]
    lines.append("Fix the remaining failures with the smallest change. Do not add skips beyond one the issue "
                 "proposes, weaken assertions, or retag tests to hide a failure.")
    body = "\n".join(lines)
    return body if len(body) <= MAX_COMMENT else body[:MAX_COMMENT] + "\n...[truncated]"


def review_feedback_body(k, rounds, comments):
    lines = [
        f"Copilot code review left these comments on this pull request (review {k} of {rounds}). Address each one "
        "with the smallest change. If a comment is wrong, leave the code as it is and reply to that comment saying "
        "why. Keep the change limited to the issue this pull request fixes. Do not add skips beyond one the issue "
        "proposes, weaken assertions, or retag tests.",
        "",
    ]
    for c in comments:
        where = f"`{c.get('path')}:{c.get('line') or c.get('original_line') or '?'}`"
        text = (c.get("body") or "").strip()
        if len(text) > MAX_REVIEW_COMMENT:
            text = text[:MAX_REVIEW_COMMENT] + " …"
        lines += [f"- {where} ({c.get('html_url', '')}):", "", *("  " + l for l in text.splitlines()), ""]
    body = "\n".join(lines)
    return body if len(body) <= MAX_COMMENT else body[:MAX_COMMENT] + "\n...[truncated]"


def review_notes(state):
    """Lines for the pass comment about code review findings that are left for the human."""
    lines = []
    open_review = [u for u in state.get("open_review") or [] if u]
    if open_review:
        shown = ", ".join(open_review[:10]) + (" and more" if len(open_review) > 10 else "")
        lines += ["", f"Copilot replied to {len(open_review)} code review "
                      f"{'comment' if len(open_review) == 1 else 'comments'} without changing the code; check "
                      f"{'it' if len(open_review) == 1 else 'them'} before submitting: {shown}"]
    if state.get("review_note"):
        lines += ["", f"Code review: {state['review_note']}"]
    return lines


def expecting_copilot(prs, since, minutes, now):
    """True while a watcher started for a new assignment should keep waiting for Copilot to open its PR."""
    if not minutes or since is None or now - since > datetime.timedelta(minutes=minutes):
        return False
    return not any(parse_iso(p["created_at"]) >= since - PR_WAIT_SLACK for p in prs)


class Verifier:
    def __init__(self, gh, fork, issue_repo, mapping, dashboard, upstream, log=print, sleep=time.sleep, notifier=None,
                 review_rounds=REVIEW_ROUNDS, model=CODING_MODEL):
        self.gh, self.fork, self.issue_repo, self.mapping = gh, fork, issue_repo, mapping
        # Posts as github-actions[bot]: GitHub never notifies people about their own comments, and everything
        # else is posted with the owner's token.
        self.notifier = notifier
        self.dashboard, self.upstream, self.log, self.sleep = dashboard, upstream, log, sleep
        self.review_rounds, self.model = review_rounds, model
        self.owner = fork.split("/")[0]
        self.reset = False
        self.open_count = None  # verification drafts open upstream, counted once per pass
        self.waiting = False  # set when a handled PR will move on without a human
        self.posts = 0  # status comments posted, so the status issue is refreshed only after a change

    # --- state -------------------------------------------------------------------------------------------

    def post_state(self, n, state, text):
        self.gh.write("POST", f"/repos/{self.fork}/issues/{n}/comments", {"body": f"{text}\n\n{render_marker(state)}"})
        self.posts += 1
        self.waiting = state.get("phase") in WAITING_PHASES
        return f"#{n}: {state.get('phase')} — {text.splitlines()[0][:160]}"

    def wait(self, text):
        self.waiting = True
        return text

    def notify(self, n, text):
        if not self.notifier:
            return
        try:
            self.notifier.write("POST", f"/repos/{self.fork}/issues/{n}/comments", {"body": f"@{self.owner} {text}"})
        except GitHubError as e:  # the result is already recorded; a missed notification must not fail the run
            self.log(f"#{n}: notification failed: {e}")

    def label(self, repo, n, name):
        self.gh.write("POST", f"/repos/{repo}/issues/{n}/labels", {"labels": [name]})

    def unlabel(self, pr, name):
        if name not in {l["name"] for l in pr.get("labels") or []}:
            return
        try:
            self.gh.write("DELETE", f"/repos/{self.fork}/issues/{pr['number']}/labels/{urllib.parse.quote(name)}")
        except GitHubError as e:
            if e.status != 404:
                raise

    # --- GitHub lookups ----------------------------------------------------------------------------------

    def copilot_prs(self):
        prs = self.gh.get_all(f"/repos/{self.fork}/pulls?state=open&base={BASE_BRANCH}")
        return [p for p in prs if p["head"]["repo"] and p["head"]["repo"]["full_name"] == self.fork
                and p["head"]["ref"].startswith("copilot/")]

    def latest_copilot_run(self, pr):
        ref = urllib.parse.quote(pr["head"]["ref"], safe="")
        runs = self.gh.get(f"/repos/{self.fork}/actions/runs?branch={ref}&event=dynamic&per_page=20")
        # Copilot code review runs on the same branch; only the coding agent's sessions count.
        runs = [r for r in runs.get("workflow_runs", []) if (r.get("path") or "").startswith(AGENT_RUN_PATH)]
        return runs[0] if runs else None

    @staticmethod
    def copilot_busy(pr, run):
        # The title is only a fallback for the moment before the session's run is listed: a session that crashes
        # can leave "[WIP]" behind.
        if run:
            return run["status"] != "completed"
        return pr["title"].startswith("[WIP]")

    def linked_issue(self, n):
        owner, name = self.fork.split("/")
        data = self.gh.graphql(
            "query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n)"
            "{closingIssuesReferences(first:10){nodes{number repository{nameWithOwner}}}}}}",
            owner=owner, name=name, n=n,
        )
        for node in data["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]:
            if node["repository"]["nameWithOwner"] == self.issue_repo:
                return self.gh.get(f"/repos/{self.issue_repo}/issues/{node['number']}")
        return None

    def owner_allowed_any_files(self, pr):
        """True if the fork owner, not anyone else, added the label that lifts the file guard."""
        if ANY_FILES_LABEL not in {l["name"] for l in pr.get("labels") or []}:
            return False
        events = self.gh.get_all(f"/repos/{self.fork}/issues/{pr['number']}/events")
        added = [e for e in events if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == ANY_FILES_LABEL]
        return bool(added) and (added[-1].get("actor") or {}).get("login") == self.owner

    def upstream_pr(self, branch):
        head = urllib.parse.quote(f"{self.owner}:{branch}", safe="")
        prs = self.gh.get(f"/repos/{self.upstream}/pulls?state=all&head={head}&per_page=5")
        return prs[0] if prs else None

    def can_open_draft(self):
        # Search indexes new PRs late, so drafts opened during this run are added to one count per run.
        if self.open_count is None:
            q = f"repo:{self.upstream} is:pr is:open author:{self.owner} head:{VERIFY_PREFIX}"
            self.open_count = self.gh.get(f"/search/issues?q={urllib.parse.quote(q)}&per_page=1")["total_count"]
        return self.open_count < MAX_OPEN

    def upstream_head_is(self, number, sha):
        return self.gh.get(f"/repos/{self.upstream}/pulls/{number}")["head"]["sha"] == sha

    def wait_for_head(self, number, sha):
        """Prow tests the PR head it reads when it handles /test, so wait until GitHub shows the force-push."""
        if getattr(self.gh, "dry_run", False):
            return True
        checks = HEAD_WAIT_SECONDS // 5
        for attempt in range(checks + 1):
            if self.upstream_head_is(number, sha):
                return True
            if attempt < checks:
                self.sleep(5)
        return False

    # --- actions -----------------------------------------------------------------------------------------

    def target_names(self, issue, tabs):
        """The issue's failing tests in the latest periodic build, for the commit message; empty if unreadable."""
        try:
            failures, _, _ = periodic_failures(tabs, self.dashboard)
        except Exception as e:  # the message only falls back to the changed packages
            self.log(f"couldn't read the issue's failing tests for the commit message: {e}")
            return []
        sigs = issue_signatures(issue.get("body"))
        return dedupe([t for f in failures if f.get("signature") in sigs for _, t in failing_tests(f)])

    def ask_copilot(self, pr, text):
        """Start a follow-up Copilot session on the PR's branch with the pinned model.

        Returns the task ID, or None and a note when the agent tasks API refused and an @copilot comment, which runs
        on Auto, was posted instead."""
        prompt = text if len(text) <= MAX_PROMPT else text[:MAX_PROMPT] + "\n...[truncated]"
        try:
            task = self.gh.write("POST", f"/agents/repos/{self.fork}/tasks", {
                "prompt": prompt, "model": self.model, "head_ref": pr["head"]["ref"],
                "base_ref": (pr.get("base") or {}).get("ref", BASE_BRANCH),
            }, fake={"id": "dry-run"})
            return task["id"], ""
        except GitHubError as e:
            if e.status is None or e.status == 429 or e.status >= 500:
                raise
            self.log(f"#{pr['number']}: agent tasks API refused: {e}")
            self.gh.write("POST", f"/repos/{self.fork}/issues/{pr['number']}/comments", {"body": f"@copilot {text}"})
            return None, (f" The agent tasks API refused (HTTP {e.status}), so the request went in an `@copilot` "
                          f"comment, which runs on the Auto model instead of `{self.model}`.")

    def copilot_finished(self, state, run):
        """True once the session started for the last feedback has ended."""
        if state.get("task"):
            task = self.gh.get(f"/agents/repos/{self.fork}/tasks/{state['task']}")
            return task.get("state") in TASK_DONE_STATES
        since = state.get("feedback_at", "")
        return bool(run and run["status"] == "completed" and run["created_at"] > since)

    def last_review_id(self, n):
        reviews = self.gh.get_all(f"/repos/{self.fork}/pulls/{n}/reviews")
        return max([r["id"] for r in reviews if (r.get("user") or {}).get("login") == REVIEWER], default=0)

    def request_review(self, pr, state, head, tree, issue_n):
        n = pr["number"]
        k = state.get("reviews", 0) + 1
        after = self.last_review_id(n)
        # A note about an earlier round going to Prow without review doesn't apply to this review.
        kept = {k: v for k, v in state.items() if k != "review_note"}
        reviewed = {**kept, "head": head, "issue": issue_n, "reviewed_tree": tree, "open_review": []}
        try:
            self.gh.write("POST", f"/repos/{self.fork}/pulls/{n}/copilot-code-review", {"review_effort": REVIEW_EFFORT})
        except GitHubError as e:
            if e.status is None or e.status == 429 or e.status >= 500:
                raise
            if e.status != 409:  # 409: a review is already pending, which is the one to wait for
                return self.promote(pr, {**reviewed, "review_note": f"Copilot code review was unavailable ({e})."})
        return self.post_state(n, {**reviewed, "phase": "reviewing", "reviews": k, "review_after": after,
                                   "review_requested_at": iso(utc_now())},
                               f"🔍 Review {k} of {self.review_rounds}: requested a Copilot code review "
                               f"({REVIEW_EFFORT}) before the next Prow round.")

    def check_review(self, pr, state):
        n = pr["number"]
        reviews = self.gh.get_all(f"/repos/{self.fork}/pulls/{n}/reviews")
        new = [r for r in reviews if (r.get("user") or {}).get("login") == REVIEWER
               and r["id"] > state.get("review_after", 0)]
        if not new:
            waited = utc_now() - parse_iso(state["review_requested_at"])
            if waited < datetime.timedelta(minutes=REVIEW_WAIT_MINUTES):
                return self.wait(f"#{n}: waiting for Copilot code review")
            return self.promote(pr, {**state, "review_note": f"Copilot code review didn't finish within "
                                                             f"{REVIEW_WAIT_MINUTES} minutes."})
        review = max(new, key=lambda r: r["id"])
        comments = self.gh.get_all(f"/repos/{self.fork}/pulls/{n}/reviews/{review['id']}/comments")
        if not comments:
            return self.promote(pr, state)
        body = review_feedback_body(state["reviews"], self.review_rounds, comments)
        task, note = self.ask_copilot(pr, body)
        return self.post_state(n, {**state, "phase": "addressing-review", "task": task, "feedback_at": iso(utc_now()),
                                   "review_comments": [c.get("html_url", "") for c in comments]},
                               f"🔍 Review {state['reviews']} of {self.review_rounds}: Copilot code review left "
                               f"{len(comments)} {'comment' if len(comments) == 1 else 'comments'}; asked Copilot "
                               f"(`{self.model}`) to address them.{note}\n\n{body}")

    def check_review_fixes(self, pr, state, run):
        """Copilot was asked to address review comments. If it ends without new code, it declined them: test the code
        as it is and leave the comments for the human."""
        n = pr["number"]
        since = state.get("feedback_at", "")
        timed_out = since and utc_now() - parse_iso(since) > datetime.timedelta(hours=FEEDBACK_HOURS)
        if not self.copilot_finished(state, run) and not timed_out:
            return self.wait(f"#{n}: waiting for Copilot to address the review")
        return self.promote(pr, {**state, "open_review": state.get("review_comments", [])})

    def squash(self, pr, tree, base, message):
        """One commit with the PR's tree on top of its merge base with sigwin-ci-base, pushed to the verify branch."""
        sha = self.gh.write("POST", f"/repos/{self.fork}/git/commits",
                            {"message": message, "tree": tree, "parents": [base]}, fake={"sha": "dry-run"})["sha"]
        ref = f"heads/{VERIFY_PREFIX}{pr['number']}"
        try:
            self.gh.get(f"/repos/{self.fork}/git/ref/{ref}")
            self.gh.write("PATCH", f"/repos/{self.fork}/git/refs/{ref}", {"sha": sha, "force": True})
        except GitHubError as e:
            if e.status != 404:
                raise
            self.gh.write("POST", f"/repos/{self.fork}/git/refs", {"ref": f"refs/{ref}", "sha": sha})
        return sha

    def sync_titles(self, pr, upstream, title, created):
        """The upstream draft carries the fix's title; the fork PR keeps it with a marker. Copilot may retitle its PR
        in any round, so both are set again each round."""
        if not created and upstream.get("title") != title:
            self.gh.write("PATCH", f"/repos/{self.upstream}/pulls/{upstream['number']}", {"title": title})
        fork_title = FORK_TITLE_PREFIX + title
        if pr["title"] != fork_title:
            self.gh.write("PATCH", f"/repos/{self.fork}/pulls/{pr['number']}", {"title": fork_title})

    def request_tests(self, upstream_n, jobs):
        c = self.gh.write("POST", f"/repos/{self.upstream}/issues/{upstream_n}/comments",
                          {"body": "\n".join(f"/test {j}" for j in jobs)}, fake={"created_at": iso(utc_now())})
        return c["created_at"]

    def promote(self, pr, state):
        n, head = pr["number"], pr["head"]["sha"]
        issue = self.linked_issue(n)
        if not issue:
            return self.post_state(n, {**state, "phase": "no-issue", "head": head},
                                   f"Can't verify upstream: this PR is not linked to an issue in {self.issue_repo}.")
        tabs = issue_tabs(issue.get("body"))
        jobs, unmapped = jobs_for_tabs(tabs, self.mapping)
        if not jobs:
            covered = ", ".join(tabs) or "none found in the issue"
            return self.post_state(n, {**state, "phase": "no-presubmit", "head": head, "issue": issue["number"]},
                                   f"No upstream presubmit covers this issue's TestGrid tabs ({covered}). "
                                   "Verify the fix by hand.")
        tree = self.gh.get(f"/repos/{self.fork}/git/commits/{head}")["tree"]["sha"]
        if state.get("tree") == tree and state.get("squash"):
            if state.get("phase") in ("fixing", "reviewing", "addressing-review"):
                return self.give_up(pr, {**state, "head": head}, state["issue"],
                                    "Copilot's new commits leave the code unchanged.")
            return self.post_state(n, {**state, "head": head},
                                   f"No code change since round {state.get('round')}; its result stands.")
        rnd = state.get("round", 0)
        if rnd >= MAX_ROUNDS:
            return self.give_up(pr, state, issue["number"], f"All {MAX_ROUNDS} verification rounds are used.")
        compare = self.gh.get(f"/repos/{self.fork}/compare/{BASE_BRANCH}...{head}")
        files = compare.get("files") or []
        if not files:
            return f"#{n}: no code changes to verify yet"
        risky = unverifiable_files(files)
        if len(files) >= MAX_COMPARE_FILES:
            risky.append(f"(at least {MAX_COMPARE_FILES} files changed; the list is incomplete)")
        if risky and not self.owner_allowed_any_files(pr):
            shown = ", ".join(f"`{f}`" for f in risky[:10]) + (" and more" if len(risky) > 10 else "")
            return self.give_up(pr, {**state, "head": head, "tree": tree}, issue["number"],
                                f"This change touches files other than Go source ({shown}), which could run "
                                "arbitrary code in CI. Review the diff; to verify it anyway, add the "
                                f"`{ANY_FILES_LABEL}` label and run the verify workflow by hand for this PR with "
                                "reset.")
        branch = f"{VERIFY_PREFIX}{n}"
        upstream = self.upstream_pr(branch)
        if upstream and upstream["state"] == "closed":
            # A reset applies to one pass, and a review ends it, so the permission to replace the draft is kept.
            if not self.reset and state.get("replace_draft") != upstream["number"]:
                return self.post_state(n, {**state, "phase": "upstream-closed", "head": head},
                                       f"The upstream draft {upstream['html_url']} was closed, so verification "
                                       "stopped. Run with --reset to open a new one.")
            state = {**state, "replace_draft": upstream["number"]}
            upstream = None
        if state.get("reviews", 0) < self.review_rounds and state.get("reviewed_tree") != tree:
            return self.request_review(pr, state, head, tree, issue["number"])
        if not upstream and not self.can_open_draft():
            if state.get("phase") == "queued" and state.get("queued_head") == head:
                return f"#{n}: queued"
            return self.post_state(n, {**state, "phase": "queued", "queued_head": head},
                                   f"Waiting to verify: {MAX_OPEN} verification drafts are already open upstream.")
        self.unlabel(pr, "prow-verified")
        self.unlabel(pr, "needs-human")
        message = commit_message(self.fork, n, files, tabs, self.dashboard, self.target_names(issue, tabs))
        squash = self.squash(pr, tree, compare["merge_base_commit"]["sha"], message)
        created = not upstream
        title = fix_title(pr["title"]) or f"Fix SIG Windows CI failures in {', '.join(tabs)}"
        if created:
            upstream = self.gh.write("POST", f"/repos/{self.upstream}/pulls", {
                "title": title, "head": f"{self.owner}:{branch}", "base": "master", "draft": True,
                "maintainer_can_modify": False,
                "body": upstream_body(self.fork, pr, self.issue_repo, issue, tabs, self.dashboard),
            }, fake={"number": 0, "html_url": f"https://github.com/{self.upstream}/pull/(dry-run)"})
            self.open_count += 1
        self.sync_titles(pr, upstream, title, created)
        new = {
            "phase": "pushed", "round": rnd + 1, "head": head, "tree": tree, "squash": squash,
            "upstream": upstream["number"], "upstream_url": upstream["html_url"], "issue": issue["number"],
            "tabs": tabs, "jobs": jobs, "unmapped": unmapped, "requested": {}, "retests": {},
            **{k: state[k] for k in ("reviews", "reviewed_tree", "open_review", "review_note") if k in state},
        }
        if not created and not self.wait_for_head(upstream["number"], squash):
            return self.post_state(n, new, f"🔄 Round {rnd + 1} of {MAX_ROUNDS}: pushed this PR as one commit to the "
                                           f"upstream draft {upstream['html_url']}; tests start once GitHub shows it.")
        return self.start_tests(n, new)

    def start_tests(self, n, state):
        requested_at = self.request_tests(state["upstream"], list(state["jobs"]))
        state = {**state, "phase": "testing", "requested": {j: requested_at for j in state["jobs"]}}
        unmapped = state.get("unmapped")
        extra = f" No presubmit covers {', '.join(unmapped)}." if unmapped else ""
        return self.post_state(n, state, f"🔄 Round {state['round']} of {MAX_ROUNDS}: testing this PR as one commit on "
                                         f"the upstream draft {state['upstream_url']} with "
                                         f"{', '.join(f'`{j}`' for j in state['jobs'])}.{extra}")

    def poll(self, pr, state):
        n = pr["number"]
        statuses = self.gh.get(f"/repos/{self.upstream}/commits/{state['squash']}/status?per_page=100")
        results = job_results(statuses.get("statuses", []), state["requested"])
        pending = [j for j, s in results.items() if s is None]
        if pending:
            oldest = min(parse_iso(state["requested"][j]) for j in pending)
            if utc_now() - oldest < datetime.timedelta(hours=STUCK_HOURS):
                return self.wait(f"#{n}: waiting for {', '.join(pending)}")
            return self.retest_or_give_up(pr, state, pending, f"Prow reported no result within {STUCK_HOURS} hours")
        failed = {j: s for j, s in results.items() if s["state"] != "success"}
        links = ", ".join(f"[{j}]({s['target_url']})" for j, s in results.items())
        # Green jobs are read too: a pass needs proof that the issue's tests ran.
        pr_failures, passed, no_tests, read_errors = [], set(), [], []
        for job, s in results.items():
            failures, ran, info = presubmit_results(s["target_url"])
            read_errors += [f"{job}: {e}" for e in info["errors"] + info["missing"]]
            if job in failed and not failures:
                no_tests.append(job)
            pr_failures += [{**f, "job": job, "prow": s["target_url"]} for f in failures]
            passed |= ran
        # Judging partial results could pass a change whose target failure sits in an unread JUnit file.
        if read_errors:
            return self.wait_or_give_up(pr, state, results, read_errors, "couldn't read all presubmit results")
        if no_tests:
            return self.retest_or_give_up(pr, state, no_tests, "the job failed without failing tests (infrastructure?)")
        tabs = sorted({t for j in results for t in state["jobs"][j]})
        periodic, periodic_errors, notes = periodic_failures(tabs, self.dashboard)
        if periodic_errors:
            return self.wait_or_give_up(pr, state, results, periodic_errors,
                                        "couldn't read the latest periodic build to compare with")
        issue = self.gh.get(f"/repos/{self.issue_repo}/issues/{state['issue']}")
        sigs = issue_signatures(issue.get("body"))
        split, fixed = classify(pr_failures, periodic, sigs)
        # Failures that the latest periodic build has too belong to other issues, so they don't fail this round.
        if not split["target"] and not split["new"]:
            gap = coverage_gap(periodic, sigs, passed, pr_failures)
            if gap:
                return self.give_up(pr, state, state["issue"], f"{gap} Runs: {links}.")
            if not failed:
                shown = ", ".join(display(f) for f in fixed)
                return self.passed(pr, state, f"all requested presubmits passed. Fixed: {shown}. Runs: {links}.")
            return self.passed(pr, state, still_red_detail(failed, split["pre-existing"], fixed, links))
        if state["round"] >= MAX_ROUNDS:
            return self.give_up(pr, state, state["issue"], f"Round {state['round']} still fails: {links}.")
        body = feedback_body(state["round"], state["upstream_url"], split, fixed, notes)
        task, note = self.ask_copilot(pr, body)
        return self.post_state(n, {**state, "phase": "fixing", "feedback_at": iso(utc_now()), "task": task},
                               f"🔧 Asked Copilot (`{self.model}`) to fix the remaining failures.{note}\n\n{body}")

    def wait_or_give_up(self, pr, state, results, errors, reason):
        finished = max(parse_iso(s["updated_at"]) for s in results.values())
        if utc_now() - finished < datetime.timedelta(hours=READ_GRACE_HOURS):
            return self.wait(f"#{pr['number']}: {reason}; retrying ({errors[0]})")
        return self.give_up(pr, state, state["issue"],
                            f"{reason} for {READ_GRACE_HOURS} hours: {'; '.join(errors[:3])}.")

    def retest_or_give_up(self, pr, state, jobs, reason):
        retests = dict(state.get("retests", {}))
        if all(retests.get(j, 0) < RETEST_LIMIT for j in jobs):
            requested_at = self.request_tests(state["upstream"], jobs)
            for j in jobs:
                retests[j] = retests.get(j, 0) + 1
            requested = {**state["requested"], **{j: requested_at for j in jobs}}
            return self.post_state(pr["number"], {**state, "requested": requested, "retests": retests},
                                   f"🔁 Re-running {', '.join(f'`{j}`' for j in jobs)}: {reason}.")
        return self.give_up(pr, state, state["issue"], f"{', '.join(jobs)}: {reason}, again after a re-run.")

    def check_feedback(self, pr, state, run):
        """Copilot was asked to fix failures. Stop if its session ended, or never started, without new code."""
        since = state.get("feedback_at", "")
        if self.copilot_finished(state, run):
            return self.give_up(pr, state, state["issue"], "Copilot ended its session without changing the code.")
        if since and utc_now() - parse_iso(since) > datetime.timedelta(hours=FEEDBACK_HOURS):
            return self.give_up(pr, state, state["issue"],
                                f"Copilot didn't change the code within {FEEDBACK_HOURS} hours of the feedback.")
        return self.wait(f"#{pr['number']}: waiting for Copilot")

    def passed(self, pr, state, detail):
        n = pr["number"]
        self.label(self.fork, n, "prow-verified")
        self.gh.write("POST", f"/repos/{self.issue_repo}/issues/{state['issue']}/comments", {
            "body": f"Verified upstream in round {state['round']}: {detail} Fix: https://github.com/{self.fork}/pull/{n}, "
                    f"upstream draft: {state['upstream_url']}."})
        result = self.post_state(n, {**state, "phase": "passed"}, "\n".join([
            f"✅ Round {state['round']}: {detail}",
            *review_notes(state),
            "",
            f"The upstream draft {state['upstream_url']} stays on hold. To submit it: close this PR so automation "
            "leaves the draft alone, review the change, rewrite the commit message and title, remove the `/uncc` "
            "line from the description, comment `/hold cancel`, then mark it ready for review.",
        ]))
        self.notify(n, f"✅ Verification passed in round {state['round']}. The upstream draft "
                       f"{state['upstream_url']} is waiting for you.")
        return result

    def give_up(self, pr, state, issue_n, reason):
        n = pr["number"]
        self.unlabel(pr, "prow-verified")
        self.label(self.fork, n, "needs-human")
        upstream = state.get("upstream_url", "")
        self.gh.write("POST", f"/repos/{self.issue_repo}/issues/{issue_n}/comments", {
            "body": f"Automatic fixing stopped: {reason} Fix: https://github.com/{self.fork}/pull/{n}"
                    + (f", upstream draft: {upstream} (kept open)." if upstream else ".")})
        result = self.post_state(n, {**state, "phase": "needs-human"},
                                 f"⛔ Stopping automatic verification: {reason} A human needs to take over."
                                 + (f" The upstream draft {upstream} stays open." if upstream else ""))
        self.notify(n, f"⛔ Automatic verification stopped and needs you: {reason}")
        return result

    # --- driver ------------------------------------------------------------------------------------------

    def handle(self, pr, reset=False):
        n = pr["number"]
        self.reset = reset
        self.waiting = False
        # Fetch again: handling earlier PRs can take minutes, and Copilot may have pushed since the list was read.
        pr = self.gh.get(f"/repos/{self.fork}/pulls/{n}")
        if pr["state"] != "open":
            return f"#{n}: closed"
        comments = self.gh.get_all(f"/repos/{self.fork}/issues/{n}/comments")
        state = {} if reset else parse_marker(comments, self.owner)
        phase = state.get("phase")
        if phase in STOP_PHASES:
            return f"#{n}: {phase}"
        run = self.latest_copilot_run(pr)
        if self.copilot_busy(pr, run):
            return self.wait(f"#{n}: Copilot is working")
        # A queued PR keeps its head while it waits for a free draft slot, so it's retried explicitly.
        if state.get("head") != pr["head"]["sha"] or phase == "queued":
            return self.promote(pr, state)
        if phase == "pushed":
            if self.upstream_head_is(state["upstream"], state["squash"]):
                return self.start_tests(n, state)
            return self.wait(f"#{n}: waiting for the upstream draft to show the new commit")
        if phase == "testing":
            return self.poll(pr, state)
        if phase == "fixing":
            return self.check_feedback(pr, state, run)
        if phase == "reviewing":
            return self.check_review(pr, state)
        if phase == "addressing-review":
            return self.check_review_fixes(pr, state, run)
        return f"#{n}: {phase}"


def run_pass(v, gh, args, reset):
    v.open_count = None
    prs = [gh.get(f"/repos/{args.fork}/pulls/{args.pr}")] if args.pr else v.copilot_prs()
    lines, failed, waiting = [], False, False
    for pr in prs:
        try:
            lines.append(v.handle(pr, reset=reset))
            waiting = waiting or v.waiting
        except Exception as e:  # one PR's failure must not stop the others
            failed = True
            traceback.print_exc()
            lines.append(f"#{pr['number']}: error: {e}")
    if not prs:
        lines.append("No open Copilot PRs target sigwin-ci-base.")
    return prs, lines, failed, waiting


def refresh_status(gh, issue_repo):
    """Rewrite the status issue in the triage repository. Its failure must not fail verification."""
    try:
        import sigwin_status
        sigwin_status.refresh(gh, issue_repo)
    except Exception as e:  # noqa: BLE001
        print(f"Couldn't refresh the status issue: {e}", flush=True)


def run_created_at(gh, fork):
    """When this workflow run was queued: a watcher waits for Copilot PRs opened after that."""
    run_id = os.environ.get("GITHUB_RUN_ID")
    if not run_id:
        return utc_now()
    try:
        return parse_iso(gh.get(f"/repos/{fork}/actions/runs/{run_id}")["created_at"])
    except (GitHubError, KeyError):
        return utc_now()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--fork", default="zylxjtu/kubernetes")
    p.add_argument("--issue-repo", default="zylxjtu/sigwindows-ci-triage")
    p.add_argument("--mapping", default=str(Path(__file__).resolve().parent.parent / "sigwin-presubmits.json"))
    p.add_argument("--dashboard", default="sig-windows-signal")
    p.add_argument("--pr", type=int, help="only this fork PR")
    p.add_argument("--reset", action="store_true", help="forget the PR's state and start again at round 1")
    p.add_argument("--dry-run", action="store_true", help="log writes instead of making them")
    p.add_argument("--watch-minutes", type=int, default=0,
                   help="keep checking while a PR waits on Copilot or Prow, for up to this long")
    p.add_argument("--interval", type=int, default=300, help="seconds between checks in watch mode")
    p.add_argument("--wait-for-copilot", type=int, default=0, metavar="MINUTES",
                   help="in watch mode, also wait this long for a new Copilot PR, counted from when the run was "
                        "queued; used when the watcher is started just before Copilot is assigned")
    p.add_argument("--review-rounds", type=int, default=REVIEW_ROUNDS,
                   help="Copilot code reviews per PR, each before a Prow round; 0 turns review off")
    p.add_argument("--model", default=CODING_MODEL, help="model for Copilot's follow-up sessions")
    args = p.parse_args()

    token = os.environ.get("SIGWIN_UPSTREAM_TOKEN")
    dry_run = args.dry_run or not token
    if not token:
        print("SIGWIN_UPSTREAM_TOKEN is not set: running in dry-run mode.")
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    config = json.loads(Path(args.mapping).read_text())
    gh = GitHub(token, dry_run=dry_run)
    bot_token = os.environ.get("GITHUB_TOKEN")
    notifier = GitHub(bot_token, dry_run=dry_run) if bot_token else None
    v = Verifier(gh, args.fork, args.issue_repo, config["tabs"], args.dashboard, config["upstream"], notifier=notifier,
                 review_rounds=args.review_rounds, model=args.model)

    # A dry run never advances state, so watching it would only repeat itself.
    deadline = time.monotonic() + (0 if dry_run else args.watch_minutes * 60)
    since = run_created_at(gh, args.fork) if args.wait_for_copilot and not args.pr else None
    passes, any_failed = 0, False
    while True:
        passes += 1
        posts = v.posts
        prs, lines, failed, waiting = run_pass(v, gh, args, reset=args.reset and passes == 1)
        if v.posts > posts and not dry_run:
            refresh_status(gh, args.issue_repo)
        if expecting_copilot(prs, since, args.wait_for_copilot, utc_now()):
            waiting = True
            lines.append(f"Waiting for Copilot to open a PR (up to {args.wait_for_copilot} minutes).")
        any_failed = any_failed or failed
        report = "\n".join(f"- {l}" for l in lines)
        print(f"Pass {passes}:\n{report}", flush=True)
        if not waiting or time.monotonic() + args.interval > deadline:
            break
        time.sleep(args.interval)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"### SIG Windows upstream verification{' (dry run)' if dry_run else ''}\n\n"
                    f"After {passes} check(s):\n\n{report}\n")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as f:
            f.write(f"waiting={'true' if waiting and not dry_run else 'false'}\n")
    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
