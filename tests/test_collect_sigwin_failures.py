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
    def select(self, overall, last_triaged=None):
        return collector.select_build(overall, BUILDS, last_triaged)

    def test_skips_running_build_and_selects_latest_finished_failure(self):
        overall = collector.expand_rle([
            {"count": 1, "value": RUNNING}, {"count": 2, "value": FAIL}, {"count": 2, "value": PASS},
        ])
        sel = self.select(overall)
        self.assertEqual((sel["build"], sel["new"]), ("104", True))

    def test_older_failure_is_ignored_when_latest_finished_build_passed(self):
        self.assertIsNone(self.select([RUNNING, PASS, FAIL, FAIL, FAIL]))

    def test_only_builds_newer_than_last_triaged_are_new(self):
        self.assertFalse(self.select([FAIL, PASS, PASS, PASS, PASS], last_triaged="105")["new"])
        self.assertTrue(self.select([FAIL, PASS, PASS, PASS, PASS], last_triaged="104")["new"])

    def test_unparsable_last_triaged_counts_as_new(self):
        self.assertTrue(self.select([FAIL, PASS, PASS, PASS, PASS], last_triaged="")["new"])


class RunningBuildTest(unittest.TestCase):
    @staticmethod
    def collect(statuses):
        table = {
            "query": "kubernetes-ci-logs/logs/job",
            "changelists": ["105", "104", "103"],
            "tests": [{"name": "job.Overall", "statuses": statuses}],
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
            return collector.collect_tab("tab", {}, args, None, pathlib.Path(d))

    def test_failed_column_without_finished_json_is_treated_as_running(self):
        info = self.collect([{"count": 2, "value": FAIL}, {"count": 1, "value": PASS}])
        self.assertEqual(info["selected"]["build"], "104")
        self.assertEqual(info["running_builds"], ["105"])
        self.assertEqual(info["recent"], "RFP")
        self.assertEqual(info["finished"]["revision"], "v1")
        self.assertEqual(info["errors"], [])

    def test_nothing_selected_when_build_behind_running_one_passed(self):
        info = self.collect([{"count": 1, "value": FAIL}, {"count": 2, "value": PASS}])
        self.assertIsNone(info["selected"])
        self.assertEqual(info["running_builds"], ["105"])
        self.assertEqual(info["recent"], "RPP")
        self.assertEqual((info["latest_build"], info["result"]), ("104", "passed"))


class SummaryTest(unittest.TestCase):
    @staticmethod
    def tab(name, priority, result, new=False, outcome=None, junit=None):
        t = {"tab": name, "priority": priority, "result": result, "new": new, "outcome": outcome,
             "latest_build": "1" if result else None, "prow_url": "u", "recent": "", "errors": [], "missing": []}
        t.update(collector.test_counts({"junit": junit}))
        return t

    def test_passing_first_then_failing_then_unknown_with_priority_second(self):
        junit = {"files": [{}], "cases": 10, "failed": 2, "skipped": 3}
        tabs = [
            self.tab("f2", 2, "failed"), self.tab("u1", 1, None),
            self.tab("f1", 1, "failed", new=True, outcome="test_failures", junit=junit),
            self.tab("p2", 2, "passed"), self.tab("p1", 1, "passed"),
        ]
        rows = [line for line in collector.render_summary(tabs, 0) if line.startswith("| ") and "Tab" not in line]
        self.assertEqual([r.split(" | ")[2] for r in rows], ["p1", "p2", "f1", "f2", "u1"])
        self.assertIn("| 5 | 2 | 7 | test_failures |", rows[2])
        self.assertIn("| — | — | — | triaged earlier |", rows[3])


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


class ApplyReportedTest(unittest.TestCase):
    def apply(self, pending=None, reported=None, state=None):
        with tempfile.TemporaryDirectory() as d:
            if pending is not None:
                pathlib.Path(d, collector.PENDING_FILE).write_text(json.dumps(pending))
            if reported is not None:
                pathlib.Path(d, collector.REPORTED_FILE).write_text(json.dumps(reported))
            return collector.apply_reported(state or {"a": "100", "b": "100"}, d)

    PENDING = {"token": "run-2", "state": {"a": "105", "b": "106", "c": "107"}}

    def test_matching_token_applies_only_reported_tabs(self):
        state, applied, _ = self.apply(self.PENDING, {"token": "run-2", "tabs": ["a", "c"]})
        self.assertEqual(state, {"a": "105", "b": "100", "c": "107"})
        self.assertEqual(applied, ["a", "c"])

    def test_stale_or_missing_list_applies_nothing(self):
        for reported in ({"token": "run-1", "tabs": ["a", "b", "c"]}, None):
            state, applied, _ = self.apply(self.PENDING, reported)
            self.assertEqual((state, applied), ({"a": "100", "b": "100"}, []))

    def test_never_moves_a_tab_backwards(self):
        state, applied, _ = self.apply(self.PENDING, {"token": "run-2", "tabs": ["a"]}, {"a": "200"})
        self.assertEqual((state, applied), ({"a": "200"}, []))


class PriorityTest(unittest.TestCase):
    @staticmethod
    def tab(name, priority, sig):
        return {
            "tab": name, "priority": priority, "selected": {"new": True},
            "failures": [{"signature": sig, "name": f"test-{sig}", "excerpt": "", "setup": False}],
        }

    def test_priority_1_sorts_first_and_a_shared_cluster_takes_highest_priority(self):
        tabs = [
            self.tab("p2-a", 2, "aaaaaaaaaaaa"), self.tab("p2-b", 2, "aaaaaaaaaaaa"),
            self.tab("p1-b", 1, "bbbbbbbbbbbb"),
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


class SourceTest(unittest.TestCase):
    PANIC = (
        "[PANICKED] runtime error: slice bounds out of range [-1:]\n"
        "In [It] at: runtime/panic.go:859 @ 12/04/26 10:00:00.000\n"
        "k8s.io/kubernetes/test/e2e/windows.getGmsaDomainIP(...)\n"
        "\tk8s.io/kubernetes/test/e2e/windows/gmsa_full.go:543\n"
        "\t/home/prow/go/src/k8s.io/kubernetes/test/e2e/windows/gmsa_full.go:204 +0x1a\n"
        "\t/root/go/pkg/mod/github.com/onsi/ginkgo/v2@v2.22.0/internal/node.go:475\n"
    )

    def test_location_skips_go_runtime_frames(self):
        self.assertEqual(collector.failure_location(self.PANIC), "k8s.io/kubernetes/test/e2e/windows/gmsa_full.go")
        at = "In [It] at: k8s.io/kubernetes/test/e2e/windows/eviction.go:230 @ x\n" + self.PANIC
        self.assertEqual(collector.failure_location(at), "k8s.io/kubernetes/test/e2e/windows/eviction.go")
        self.assertEqual(collector.failure_location("kubelet_pods_test.go:11148: mismatch"), "")

    def test_tested_commit_from_revision_or_unit_log(self):
        self.assertEqual(collector.tested_commit("v1.35.11-7+d06ebb6f157f94"), "d06ebb6f157f94")
        log = "buildFlags: -X 'k8s.io/client-go/pkg/version.gitCommit=6892fb29c376b8a1' -X x"
        self.assertEqual(collector.tested_commit("master", log), "6892fb29c376b8a1")
        self.assertIsNone(collector.tested_commit("master", "no commit here"))

    def test_source_frames_map_and_verify_paths(self):
        existing = {
            f"{collector.K8S_RAW}/abc1234/test/e2e/windows/gmsa_full.go",
            f"{collector.K8S_RAW}/abc1234/pkg/kubelet/allocation/allocation_manager_test.go",
        }
        frames = collector.source_frames(self.PANIC, "Kubernetes e2e suite", "[It] gmsa", "abc1234", existing.__contains__)
        self.assertEqual([(f["path"], f["line"]) for f in frames],
                         [("test/e2e/windows/gmsa_full.go", 543), ("test/e2e/windows/gmsa_full.go", 204)])
        self.assertEqual(frames[0]["url"], "https://github.com/kubernetes/kubernetes/blob/abc1234/test/e2e/windows/gmsa_full.go#L543")

        unit = "allocation_manager_test.go:3460: expected TestInfeasible\nkubelet_pods_test.go:11148: mismatch"
        frames = collector.source_frames(unit, "[sig-node] k8s.io/kubernetes/pkg/kubelet", "allocation", "abc1234",
                                         existing.__contains__)
        self.assertEqual([f["path"] for f in frames], ["pkg/kubelet/allocation/allocation_manager_test.go"])
        self.assertEqual(collector.source_frames(unit, "c", "n", None, existing.__contains__), [])


class LocalIssuesTest(unittest.TestCase):
    def test_reports_copilot_assignment(self):
        issues = [
            {"number": 1, "title": "a", "html_url": "u1", "labels": [], "comments": 0, "body": "sigwin-sig:aaaaaaaaaaaa",
             "assignees": [{"login": "Copilot"}]},
            {"number": 2, "title": "b", "html_url": "u2", "labels": [], "comments": 0, "body": "", "assignees": []},
        ]
        with mock.patch.object(collector, "github_json", lambda path: issues):
            got = collector.collect_local_issues("me/repo")
        self.assertEqual([(i["number"], i["copilot_assigned"]) for i in got], [(1, True), (2, False)])
        self.assertEqual(got[0]["signatures"], ["aaaaaaaaaaaa"])


class IssueMatchTest(unittest.TestCase):
    UNIT_TEXT = "=== RUN   TestB\n--- FAIL: TestB (0.00s)\n    --- FAIL: TestB/sub (0.00s)\n--- FAIL: TestA (0.01s)\n"

    def test_keys_name_go_tests_or_hash_other_cases(self):
        keys = collector.test_keys("allocation", "[sig-node] k8s.io/kubernetes/pkg/kubelet", self.UNIT_TEXT)
        self.assertEqual(keys, ["pkg/kubelet/allocation.TestA", "pkg/kubelet/allocation.TestB"])
        e2e = "Kubernetes e2e suite.[It] [sig-windows] [Feature:GMSA] GMSA should work"
        a = collector.test_keys(e2e, "Kubernetes e2e suite", "[FAILED] boom")
        b = collector.test_keys(e2e, "Kubernetes e2e suite", "[FAILED] a different error")
        self.assertEqual(a, b)
        self.assertRegex(a[0], r"^case\.[0-9a-f]{12}$")
        # Tokens in an issue round-trip through the regex, without trailing punctuation.
        found = collector.LOCAL_TEST_RE.findall(f"Signatures: sigwin-sig:{'a' * 12} sigwin-test:{keys[0]}. sigwin-test:{a[0]}")
        self.assertEqual(found, [keys[0], a[0]])

    def cluster(self, sig, keys):
        tabs = [{"tab": "windows-unit-master", "priority": 1, "selected": {"new": True},
                 "failures": [{"signature": sig, "name": "allocation", "excerpt": "", "setup": False, "test_keys": keys}]}]
        return collector.build_clusters(tabs, self.open, [], self.closed)[0]

    def setUp(self):
        key = "pkg/kubelet/allocation.TestA"
        self.open = [{"number": 2, "signatures": ["a" * 12], "test_keys": []},
                     {"number": 3, "signatures": [], "test_keys": [key]}]
        self.closed = [{"number": 9, "signatures": ["c" * 12], "test_keys": [], "state_reason": "not_planned",
                        "closed_at": "2026-12-01T00:00:00Z", "days_closed": 7, "copilot_assigned": True}]

    def test_an_open_issue_matches_by_test_key_when_the_signature_changed(self):
        c = self.cluster("b" * 12, ["pkg/kubelet/allocation.TestA"])
        self.assertEqual((c["local_issues"], c["closed_issues"]), ([3], []))
        self.assertEqual(self.cluster("a" * 12, [])["local_issues"], [2])
        self.assertEqual(self.cluster("d" * 12, ["pkg/kubelet/allocation.TestZ"])["local_issues"], [])

    def test_a_recently_closed_issue_is_reported_with_how_it_was_closed(self):
        c = self.cluster("c" * 12, [])
        self.assertEqual(c["local_issues"], [])
        self.assertEqual(c["closed_issues"], [{"number": 9, "state_reason": "not_planned",
                                                "closed_at": "2026-12-01T00:00:00Z", "days_closed": 7,
                                                "copilot_assigned": True}])

    def test_closed_issues_come_from_the_lookback_window(self):
        now = collector.parse_time("2026-12-08T00:00:00Z")
        issue = lambda n, closed, reason: {"number": n, "title": "t", "html_url": "u", "labels": [], "comments": 0,
                                            "body": f"sigwin-test:pkg/x.Test{n}", "assignees": [],
                                            "closed_at": closed, "state_reason": reason}
        issues = [issue(1, "2026-12-01T00:00:00Z", "completed"), issue(2, "2026-01-01T00:00:00Z", "completed"),
                  issue(3, "2026-11-20T00:00:00Z", None)]
        paths = []
        with mock.patch.object(collector, "github_json", lambda path: paths.append(path) or issues):
            got = collector.collect_closed_issues("me/repo", now)
        self.assertIn("state=closed", paths[0])
        self.assertEqual([(i["number"], i["state_reason"], i["days_closed"], i["test_keys"]) for i in got],
                         [(1, "completed", 7, ["pkg/x.Test1"]), (3, "completed", 18, ["pkg/x.Test3"])])


class UpstreamPRTest(unittest.TestCase):
    E2E = "Kubernetes e2e suite.[It] [sig-windows] [Feature:GMSA] [Serial] GMSA support works end to end [Slow]"

    def test_search_terms_use_test_names_never_bare_packages(self):
        unit = {"kind": "test", "tests": ["kubelet"], "test_keys": ["pkg/kubelet.TestSwap", "case.0123456789ab"]}
        self.assertEqual(collector.upstream_search_terms(unit), [("TestSwap", "pkg/kubelet")])
        e2e = {"kind": "test", "tests": [self.E2E], "test_keys": ["case.0123456789ab"]}
        self.assertEqual(collector.upstream_search_terms(e2e), [("GMSA support works end to end", "test/e2e")])
        package_only = {"kind": "test", "tests": ["kubelet"], "test_keys": ["case.0123456789ab"]}
        infra = {"kind": "job_timeout", "tests": ["ci-job.Overall"], "test_keys": []}
        self.assertEqual((collector.upstream_search_terms(package_only), collector.upstream_search_terms(infra)), ([], []))
        self.assertEqual(collector.test_keys("tools", "k8s.io/client-go", "--- FAIL: TestX (0.00s)"),
                         ["staging/src/k8s.io/client-go/tools.TestX"])

    def test_only_prs_changing_the_test_package_count(self):
        prs = {
            144761: ("zylxjtu", "fix-windows-unit-tests", ["pkg/kubelet/kubelet_pods_test.go"]),
            142372: ("other", "userns", ["pkg/kubelet/userns/mapping.go"]),  # names the test, fixes something else
            144760: ("zylxjtu", "sigwin-verify/pr-3", ["pkg/kubelet/kubelet_pods_test.go"]),  # our own draft
        }

        def fake(path):
            if path.startswith("/search/issues"):
                return {"items": [{"number": n} for n in prs]}
            n = int(path.split("/")[5])
            author, ref, files = prs[n]
            if path.endswith("/files?per_page=100"):
                return [{"filename": f} for f in files]
            return {"title": f"PR {n}", "html_url": f"u{n}", "user": {"login": author}, "head": {"ref": ref}}

        clusters = [{"kind": "test", "tests": ["kubelet"], "test_keys": ["pkg/kubelet.TestSwap"]}]
        errors = []
        with mock.patch.object(collector, "github_json", fake):
            collector.find_upstream_prs(clusters, errors, sleep=lambda _: None)
        self.assertEqual(([p["number"] for p in clusters[0]["upstream_prs"]], clusters[0]["upstream_prs_checked"]),
                         ([144761], True))
        # A failed lookup leaves the cluster unchecked, so no fix starts on a guess.
        with mock.patch.object(collector, "github_json", side_effect=collector.FetchError("HTTP 403 rate limited", True)):
            collector.find_upstream_prs(clusters, errors, sleep=lambda _: None)
        self.assertEqual((clusters[0]["upstream_prs"], clusters[0]["upstream_prs_checked"]), ([], False))
        self.assertIn("TestSwap", errors[-1])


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


class JUnitTest(unittest.TestCase):
    def test_passed_cases_exclude_failed_and_skipped_ones(self):
        data = (b'<testsuite><testcase classname="e2e" name="ran"/>'
                b'<testcase classname="e2e" name="skipped"><skipped/></testcase>'
                b'<testcase classname="e2e" name="failed"><failure>boom</failure></testcase></testsuite>')
        passed = set()
        cases, failed, skipped, failures = collector.parse_junit(data, passed=passed)
        self.assertEqual((cases, failed, skipped, [f["name"] for f in failures]), (3, 1, 1, ["failed"]))
        self.assertEqual(passed, {("e2e", "ran")})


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
