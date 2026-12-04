import importlib.util
import pathlib
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / ".github" / "scripts" / "sync_fork_bases.py"
spec = importlib.util.spec_from_file_location("sync", SCRIPT)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

UPSTREAM_SHA = "a" * 40


class FakeApi:
    def __init__(self, base_sha=None, fast_forward=True):
        self.base_sha, self.fast_forward, self.writes = base_sha, fast_forward, []

    def __call__(self, method, path, token, body=None):
        if path == "/repos/me/k8s":
            return {"parent": {"full_name": "kubernetes/kubernetes", "default_branch": "master"}}
        if path == "/repos/kubernetes/kubernetes/git/ref/heads/master":
            return {"object": {"sha": UPSTREAM_SHA}}
        if method == "GET" and path.endswith(f"/git/ref/heads/{sync.BASE_BRANCH}"):
            if self.base_sha is None:
                raise sync.ApiError(404, "Not Found")
            return {"object": {"sha": self.base_sha}}
        if method == "PATCH" and not self.fast_forward:
            raise sync.ApiError(422, "Update is not a fast forward")
        self.writes.append((method, body))
        return {}


class SyncForkTest(unittest.TestCase):
    def test_creates_missing_base_at_upstream_tip(self):
        fake = FakeApi()
        self.assertEqual(sync.sync_fork("me/k8s", "t", fake)["status"], "created")
        self.assertEqual(fake.writes, [("POST", {"ref": f"refs/heads/{sync.BASE_BRANCH}", "sha": UPSTREAM_SHA})])

    def test_up_to_date_base_is_left_alone(self):
        fake = FakeApi(base_sha=UPSTREAM_SHA)
        self.assertEqual(sync.sync_fork("me/k8s", "t", fake)["status"], "up-to-date")
        self.assertEqual(fake.writes, [])

    def test_fast_forwards_without_forcing(self):
        fake = FakeApi(base_sha="b" * 40)
        self.assertEqual(sync.sync_fork("me/k8s", "t", fake)["status"], "updated")
        self.assertEqual(fake.writes, [("PATCH", {"sha": UPSTREAM_SHA, "force": False})])

    def test_diverged_base_is_reported_not_forced(self):
        result = sync.sync_fork("me/k8s", "t", FakeApi(base_sha="b" * 40, fast_forward=False))
        self.assertEqual(result["status"], "error")


class StagedTest(unittest.TestCase):
    def test_detects_staged_in_safe_outputs_block_only(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d, "w.md")
            path.write_text("---\non:\n  staged: true\nsafe-outputs:\n  create-issue:\n    max: 1\n---\n")
            self.assertFalse(sync.is_staged(path))
            path.write_text("---\nsafe-outputs:\n  staged: true  # preview\n  create-issue:\n    max: 1\n---\n")
            self.assertTrue(sync.is_staged(path))


if __name__ == "__main__":
    unittest.main()
