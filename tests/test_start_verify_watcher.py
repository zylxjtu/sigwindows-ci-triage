import importlib.util
import pathlib
import sys
import tempfile
import unittest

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

    def test_staged_workflow_starts_nothing(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as md:
            md.write("---\nsafe-outputs:\n  staged: true\n---\n")
            md.flush()
            sys.argv = ["start_verify_watcher.py", "me/k8s", "--wait-for-copilot", "30", "--skip-if-staged", md.name]
            original, called = watcher.start_watcher, []
            watcher.start_watcher = lambda *a, **k: called.append(a)
            try:
                self.assertEqual(watcher.main(), 0)
            finally:
                watcher.start_watcher = original
            self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
