#!/usr/bin/env python3
"""Start the upstream verification watcher in the fork before Copilot is assigned.

GitHub holds workflow runs that Copilot triggers until a human approves them, so verification can't start when
Copilot's session ends. Instead, the workflow that assigns Copilot starts the watcher first, as the token's owner:
the watcher waits for Copilot's PR to appear and then follows it through Prow.
"""

import argparse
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


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("fork", help="fork that runs the verification workflow, as owner/repo")
    p.add_argument("--wait-for-copilot", type=int, required=True, metavar="MINUTES",
                   help="how long the watcher waits for a new Copilot PR to appear")
    p.add_argument("--skip-if-staged", metavar="WORKFLOW_MD",
                   help="do nothing when this workflow's safe outputs are staged")
    args = p.parse_args()

    token = os.environ.get("GH_TOKEN", "")
    if args.skip_if_staged and is_staged(args.skip_if_staged):
        print("Staged mode: verification watcher not started.")
    elif not token:
        print("GH_AW_AGENT_TOKEN is not set: verification watcher not started.")
    else:
        try:
            start_watcher(args.fork, token, args.wait_for_copilot)
            print(f"Started {WORKFLOW} in {args.fork}; it waits up to {args.wait_for_copilot} minutes for Copilot's PR.")
        except (ApiError, OSError) as e:
            # Assigning Copilot matters more; verification can still be started by hand.
            print(f"::warning::Couldn't start the verification watcher in {args.fork}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
