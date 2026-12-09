#!/usr/bin/env python3
"""Start the upstream verification watcher in the fork before Copilot is assigned.

GitHub holds workflow runs that Copilot triggers until a human approves them, so verification can't start when
Copilot's session ends. Instead, the workflow that assigns Copilot starts the watcher first, as the token's owner:
the watcher waits for Copilot's PR to appear and then follows it through Prow.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_fork_bases import ApiError, api, is_staged  # noqa: E402

WORKFLOW = "sigwin-prow-verify.yml"
REF = "copilot-setup"


def start_watcher(fork, token, wait_minutes, call=api):
    call("POST", f"/repos/{fork}/actions/workflows/{WORKFLOW}/dispatches", token,
         {"ref": REF, "inputs": {"wait_for_copilot": str(wait_minutes)}})


def actions_disabled(error):
    """GitHub can turn Actions off on a fork to save compute. The Actions permissions API still says enabled, and only
    the repository owner can turn it back on, from the Actions page; a dispatch is the one call that reveals it."""
    return isinstance(error, ApiError) and error.status == 422 and "disabled" in str(error).lower()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("fork", help="fork that runs the verification workflow, as owner/repo")
    p.add_argument("--wait-for-copilot", type=int, required=True, metavar="MINUTES",
                   help="how long the watcher waits for a new Copilot PR to appear")
    p.add_argument("--skip-if-staged", metavar="WORKFLOW_MD",
                   help="do nothing when this workflow's safe outputs are staged")
    p.add_argument("--out", default="/tmp/gh-aw/agent/sigwin/fork_actions.json",
                   help="where to record the result for the agent")
    args = p.parse_args()

    token = os.environ.get("GH_TOKEN", "")
    status, detail = "started", ""
    if args.skip_if_staged and is_staged(args.skip_if_staged):
        status, detail = "staged", "Staged mode: verification watcher not started."
        print(detail)
    elif not token:
        status, detail = "no-token", "GH_AW_AGENT_TOKEN is not set: verification watcher not started."
        print(detail)
    else:
        try:
            start_watcher(args.fork, token, args.wait_for_copilot)
            print(f"Started {WORKFLOW} in {args.fork}; it waits up to {args.wait_for_copilot} minutes for Copilot's PR.")
        except (ApiError, OSError) as e:
            # Copilot's sessions run on Actions in the fork too, so a disabled fork also blocks the fix itself.
            # Any other error leaves assignment alone: verification can still be started by hand.
            status, detail = ("disabled" if actions_disabled(e) else "error"), str(e)
            print(f"::warning::Couldn't start the verification watcher in {args.fork}: {e}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"forks": {args.fork: {"status": status, "detail": detail}}}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
