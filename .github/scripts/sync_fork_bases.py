#!/usr/bin/env python3
"""Point a `sigwin-ci-base` branch in each fork at the tip of its upstream's default branch.

The Copilot coding agent branches from this base, so each draft PR starts from
current upstream code while the forks' own default branches stay untouched.
Updates are fast-forward only. Results go to a JSON file for the triage agent,
which skips forks whose base could not be synced.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
BASE_BRANCH = "sigwin-ci-base"


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


def api(method, path, token, body=None):
    req = urllib.request.Request(
        f"{API}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "sigwindows-ci-triage-fork-sync",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read()).get("message", "")
        except ValueError:
            message = e.reason
        raise ApiError(e.code, message) from e


def is_staged(workflow_md):
    """True when the workflow's safe-outputs block sets `staged: true`."""
    text = Path(workflow_md).read_text()
    block = re.search(r"^safe-outputs:\n((?:[ \t].*\n|\n)*)", text, re.M)
    return bool(block and re.search(r"^  staged:\s*true\b", block.group(1), re.M))


def sync_fork(fork, token, call=api):
    """Create or fast-forward the fork's base branch. Returns a status dict."""
    repo = call("GET", f"/repos/{fork}", token)
    parent = repo.get("parent") or {}
    if not parent:
        return {"status": "error", "detail": f"{fork} is not a fork"}
    upstream, branch = parent["full_name"], parent["default_branch"]
    sha = call("GET", f"/repos/{upstream}/git/ref/heads/{branch}", token)["object"]["sha"]
    result = {"upstream": f"{upstream}@{branch}", "sha": sha}
    try:
        current = call("GET", f"/repos/{fork}/git/ref/heads/{BASE_BRANCH}", token)["object"]["sha"]
    except ApiError as e:
        if e.status != 404:
            raise
        call("POST", f"/repos/{fork}/git/refs", token, {"ref": f"refs/heads/{BASE_BRANCH}", "sha": sha})
        return {**result, "status": "created"}
    if current == sha:
        return {**result, "status": "up-to-date"}
    try:
        call("PATCH", f"/repos/{fork}/git/refs/heads/{BASE_BRANCH}", token, {"sha": sha, "force": False})
    except ApiError as e:
        if e.status == 422:
            return {**result, "status": "error",
                    "detail": f"{BASE_BRANCH} has commits that are not upstream; not forcing an update"}
        raise
    return {**result, "status": "updated"}


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("forks", nargs="+", help="forks to sync, as owner/repo")
    p.add_argument("--skip-if-staged", metavar="WORKFLOW_MD",
                   help="skip all writes when this workflow's safe outputs are staged")
    p.add_argument("--out", default="/tmp/gh-aw/agent/sigwin/fork_bases.json")
    args = p.parse_args()

    token = os.environ.get("GH_TOKEN", "")
    results = {}
    if args.skip_if_staged and is_staged(args.skip_if_staged):
        results = {fork: {"status": "staged", "detail": "staged mode; branch not synced"} for fork in args.forks}
    elif not token:
        results = {fork: {"status": "error", "detail": "GH_AW_AGENT_TOKEN is not set"} for fork in args.forks}
    else:
        for fork in args.forks:
            try:
                results[fork] = sync_fork(fork, token)
            except (ApiError, OSError, KeyError) as e:
                results[fork] = {"status": "error", "detail": str(e)}

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"base_branch": BASE_BRANCH, "forks": results}, indent=2))
    lines = [f"### Fork base branches (`{BASE_BRANCH}`)", "", "| Fork | Status | Upstream | Detail |", "|---|---|---|---|"]
    for fork, r in results.items():
        lines.append(f"| {fork} | {r['status']} | {r.get('upstream', '')} | {r.get('detail', '')} |")
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write("\n".join(lines) + "\n")
    # A failed sync only blocks fixes for that fork; triage itself must still run.
    return 0


if __name__ == "__main__":
    sys.exit(main())
