import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("start_verify_watcher", SCRIPTS / "start_verify_watcher.py")
watcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watcher)


class StartWatcherTest(unittest.TestCase):
    def test_dispatches_the_fork_workflow_with_the_wait(self):
        calls = []
        watcher.start_watcher("me/k8s", "t", 30, call=lambda *a: calls.append(a))
        self.assertEqual(calls, [("POST", "/repos/me/k8s/actions/workflows/sigwin-prow-verify.yml/dispatches", "t",
                                  {"ref": "copilot-setup", "inputs": {"wait_for_copilot": "30"}})])

    def run_main(self, tmp, *extra, start=None, token="t"):
        out = pathlib.Path(tmp, "fork_actions.json")
        sys.argv = ["start_verify_watcher.py", "me/k8s", "--wait-for-copilot", "30", "--out", str(out), *extra]
        original, called = watcher.start_watcher, []

        def fake(*a, **k):
            called.append(a)
            if start:
                raise start

        watcher.start_watcher = fake
        try:
            with mock.patch.dict(os.environ, {"GH_TOKEN": token}):
                self.assertEqual(watcher.main(), 0)
        finally:
            watcher.start_watcher = original
        return called, json.loads(out.read_text())["forks"]["me/k8s"]

    def test_staged_workflow_starts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = pathlib.Path(tmp, "wf.md")
            md.write_text("---\nsafe-outputs:\n  staged: true\n---\n")
            called, result = self.run_main(tmp, "--skip-if-staged", str(md))
        self.assertEqual((called, result["status"]), ([], "staged"))

    def test_records_whether_actions_are_disabled_on_the_fork(self):
        disabled = watcher.ApiError(422, "Actions has been disabled for this repository.")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_main(tmp)[1]["status"], "started")
            self.assertEqual(self.run_main(tmp, start=disabled)[1]["status"], "disabled")
            self.assertEqual(self.run_main(tmp, start=watcher.ApiError(502, "bad gateway"))[1]["status"], "error")
            self.assertEqual(self.run_main(tmp, start=watcher.ApiError(422, "Unexpected inputs"))[1]["status"], "error")


if __name__ == "__main__":
    unittest.main()
