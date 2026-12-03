import argparse
import importlib.util
import json
import pathlib
import tempfile
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / ".github" / "scripts" / "collect_sigwin_failures.py"
spec = importlib.util.spec_from_file_location("collector", SCRIPT)
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)

PASS, FAIL, RUNNING = 1, 12, 4
BUILDS = ["105", "104", "103", "102", "101"]


class SelectBuildTest(unittest.TestCase):
    def select(self, overall, last_triaged=None, lookback=10):
        return collector.select_build(overall, BUILDS, last_triaged, lookback)

    def test_skips_running_build_and_picks_newest_failure(self):
        overall = collector.expand_rle([
            {"count": 1, "value": RUNNING}, {"count": 2, "value": FAIL}, {"count": 2, "value": PASS},
        ])
        sel = self.select(overall)
        self.assertEqual((sel["build"], sel["kind"], sel["new"]), ("104", "latest_failed", True))

    def test_failure_behind_a_newer_pass_is_earlier_failed(self):
        sel = self.select([PASS, FAIL, PASS, PASS, PASS])
        self.assertEqual((sel["build"], sel["kind"]), ("104", "earlier_failed"))

    def test_only_builds_newer_than_last_triaged_are_new(self):
        self.assertFalse(self.select([FAIL, PASS, PASS, PASS, PASS], last_triaged="105")["new"])
        self.assertTrue(self.select([FAIL, PASS, PASS, PASS, PASS], last_triaged="104")["new"])

    def test_failure_outside_lookback_is_ignored(self):
        self.assertIsNone(self.select([PASS, PASS, FAIL, PASS, PASS], lookback=2))

    def test_unparsable_last_triaged_counts_as_new(self):
        self.assertTrue(self.select([FAIL, PASS, PASS, PASS, PASS], last_triaged="")["new"])


class RunningBuildTest(unittest.TestCase):
    def test_failed_column_without_finished_json_is_treated_as_running(self):
        table = {
            "query": "kubernetes-ci-logs/logs/job",
            "changelists": ["105", "104", "103"],
            "tests": [{"name": "job.Overall", "statuses": [{"count": 2, "value": FAIL}, {"count": 1, "value": PASS}]}],
        }

        def fake_fetch_json(url, **kwargs):
            if "/table?" in url:
                return table
            if url.endswith("/105/finished.json"):
                raise collector.FetchError("HTTP 404", transient=False, status=404)
            if url.endswith("/104/finished.json"):
                return {"result": "FAILURE", "metadata": {"revision": "v1"}}
            return {}

        def fake_fetch(url, **kwargs):
            raise collector.FetchError("HTTP 404", transient=False, status=404)

        args = argparse.Namespace(dashboard="d", lookback=10, max_failures=30)
        with mock.patch.object(collector, "fetch_json", fake_fetch_json), \
                mock.patch.object(collector, "fetch", fake_fetch), \
                tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "tabs").mkdir()
            info = collector.collect_tab("tab", {}, args, None, pathlib.Path(d))
        self.assertEqual(info["selected"]["build"], "104")
        self.assertEqual(info["selected"]["kind"], "latest_failed")
        self.assertEqual(info["running_builds"], ["105"])
        self.assertEqual(info["recent"], "RFP")
        self.assertEqual(info["finished"]["revision"], "v1")
        self.assertEqual(info["errors"], [])


class StateTest(unittest.TestCase):
    def test_only_transient_errors_block_state(self):
        results = [
            {"tab": "permanent-gap", "selected": {"build": "105", "new": True}, "errors": [],
             "missing": ["build-log.txt: HTTP 404"], "truncated_failures": 12},
            {"tab": "transient", "selected": {"build": "104", "new": True}, "errors": ["HTTP 503"], "missing": []},
            {"tab": "not-new", "selected": {"build": "103", "new": False}, "errors": [], "missing": []},
        ]
        state = collector.advance_state({"transient": "101", "not-new": "103"}, results)
        self.assertEqual(state, {"permanent-gap": "105", "transient": "101", "not-new": "103"})

    def test_invalid_state_entries_are_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d, "state.json")
            path.write_text(json.dumps({"ok": "105", "empty": "", "url": "https://prow.k8s.io/x"}))
            state, notes = collector.load_state(path)
            self.assertEqual(state, {"ok": "105"})
            self.assertEqual(len(notes), 1)
            path.write_text("{not json")
            self.assertEqual(collector.load_state(path)[0], {})


class PriorityTest(unittest.TestCase):
    @staticmethod
    def tab(name, priority, sig, kind="latest_failed"):
        return {
            "tab": name, "priority": priority, "selected": {"new": True, "kind": kind},
            "failures": [{"signature": sig, "name": f"test-{sig}", "excerpt": "", "setup": False}],
        }

    def test_priority_1_sorts_first_and_a_shared_cluster_takes_highest_priority(self):
        tabs = [
            self.tab("p2-a", 2, "aaaaaaaaaaaa"), self.tab("p2-b", 2, "aaaaaaaaaaaa"),
            self.tab("p1-flaky", 1, "bbbbbbbbbbbb", kind="earlier_failed"),
            self.tab("p2-c", 2, "cccccccccccc"), self.tab("p1-d", 1, "cccccccccccc"),
        ]
        clusters = collector.build_clusters(tabs, [], [])
        self.assertEqual(
            [(c["signature"][0], c["priority"]) for c in clusters], [("c", 1), ("b", 1), ("a", 2)]
        )

    def test_unknown_priority_tabs_are_reported(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d, "p.json")
            path.write_text(json.dumps({"priority_1_tabs": ["capz-windows-master", "renamed-tab"]}))
            tabs, notes = collector.load_priorities(path, ["capz-windows-master", "other"])
            self.assertEqual(tabs, {"capz-windows-master", "renamed-tab"})
            self.assertIn("renamed-tab", notes[0])


class JobResolutionTest(unittest.TestCase):
    def test_lookup_order_and_validation(self):
        overall_row = {"name": "ci-kubernetes-unit-windows-master.Overall"}
        summary = {"tests": [{"test_name": "ci-kubernetes-e2enode-windows-master.Overall"}]}
        resolve = collector.resolve_gcs_prefix
        self.assertEqual(
            resolve({"query": "kubernetes-ci-logs/logs/ci-kubernetes-unit-windows-master", "tests": [overall_row]}, {}),
            ("kubernetes-ci-logs/logs/ci-kubernetes-unit-windows-master", "query"),
        )
        self.assertEqual(
            resolve({"query": "", "tests": [overall_row]}, summary),
            ("kubernetes-ci-logs/logs/ci-kubernetes-unit-windows-master", "table_overall"),
        )
        self.assertEqual(
            resolve({"tests": [{"name": "Kubernetes e2e suite.[It] x"}]}, summary),
            ("kubernetes-ci-logs/logs/ci-kubernetes-e2enode-windows-master", "summary_overall"),
        )
        self.assertEqual(resolve({"query": "not a path", "tests": []}, {}), (None, None))

    def test_sig_comes_from_classname_or_name(self):
        self.assertEqual(
            collector.test_components("kubelet", "[sig-node] k8s.io/kubernetes/pkg"), ("node", None)
        )
        self.assertEqual(
            collector.test_components("[It] [sig-windows] [Feature:Windows] GMSA support works", ""),
            ("windows", "Windows"),
        )


class RecurrenceTest(unittest.TestCase):
    ROWS = {
        "[sig-node] k8s.io/kubernetes/pkg/kubelet/allocation.state": "10/10",
        "[sig-node] k8s.io/kubernetes/pkg/kubelet/cm/cpumanager.state": "1/10",
    }

    def test_exact_row_wins_over_suffix(self):
        got = collector.find_recurrence(self.ROWS, "[sig-node] k8s.io/kubernetes/pkg/kubelet/cm/cpumanager", "state")
        self.assertEqual(got, "1/10")

    def test_ambiguous_suffix_returns_none(self):
        self.assertIsNone(collector.find_recurrence(self.ROWS, "other", "state"))


class SignatureTest(unittest.TestCase):
    LOCATION = "k8s.io/kubernetes/test/e2e/windows/eviction.go"

    def test_ignores_values_that_vary_between_runs(self):
        a = (
            "[FAILED] Timed out after 600.000s.\n"
            "<*errors.errorString | 0x16c5819f8a70>: pod2-abc12 not evicted\n"
            "In [It] at: k8s.io/kubernetes/test/e2e/windows/eviction.go:230 @ 12/03/26 19:39:59.071"
        )
        b = (
            "[FAILED] Timed out after 612.5s.\n"
            "<*errors.errorString | 0x2a1483d17b30>: pod2-x9k2m not evicted\n"
            "In [It] at: k8s.io/kubernetes/test/e2e/windows/eviction.go:241 @ 11/28/26 02:00:01.000"
        )
        self.assertEqual(collector.signature(a, self.LOCATION), collector.signature(b, self.LOCATION))

    def test_distinguishes_different_errors_and_locations(self):
        a = "[FAILED] Timed out after 600.000s.\npod2 not evicted yet"
        b = '[FAILED] Told to stop trying after 0.090s.\nExpected pod to reach phase "Running"'
        self.assertNotEqual(collector.signature(a, self.LOCATION), collector.signature(b, self.LOCATION))
        self.assertNotEqual(collector.signature(a, self.LOCATION), collector.signature(a, "other.go"))


class BuildLogExcerptTest(unittest.TestCase):
    def test_reports_prow_job_timeout(self):
        log = "partial line\n" + "\n".join([
            "  Dec  1 22:30:00.757: INFO: Creating log watcher",
            '{"component":"entrypoint","level":"error","msg":"Process did not finish before 3h0m0s timeout"}',
            "deleting cluster",
        ])
        text, last_error, timeout = collector.build_log_excerpt(log)
        self.assertEqual(timeout, "Process did not finish before 3h0m0s timeout")
        self.assertIn("Process did not finish", last_error)
        self.assertIn("## Result lines", text)


if __name__ == "__main__":
    unittest.main()
