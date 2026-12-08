import importlib.util
import json
import pathlib
import re
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / ".github" / "scripts" / "prow_verify.py"
spec = importlib.util.spec_from_file_location("prow_verify", SCRIPT)
pv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pv)

FORK, ISSUES, UPSTREAM = "me/kubernetes", "me/triage", "kubernetes/kubernetes"
HEAD, TREE, BASE = "h" * 40, "t" * 40, "b" * 40
JOB = "pull-kubernetes-unit-windows-master"
ISSUE_BODY = "Failing: https://testgrid.k8s.io/sig-windows-signal#windows-unit-master\n\nSignatures: sigwin-sig:aaaaaaaaaaaa"


def marker_comment(state, login="me"):
    return {"user": {"login": login}, "body": f"status\n\n{pv.render_marker(state)}"}


class FakeGitHub:
    def __init__(self, comments=(), busy=False, open_drafts=0, upstream=None, statuses=(), ref_exists=False,
                 labels=(), upstream_head=None, run_created="2026-12-07T00:00:00Z", files=None, events=(),
                 reviews=(), review_comments=None, task_state="completed", tasks_error=None, review_error=None):
        self.comments, self.busy, self.open = list(comments), busy, open_drafts
        self.upstream, self.statuses, self.ref_exists = upstream, list(statuses), ref_exists
        self.labels, self.upstream_head, self.run_created = list(labels), upstream_head, run_created
        self.files = files if files is not None else [{"filename": "pkg/kubelet/allocation/a_test.go"}]
        self.events = list(events)
        self.reviews, self.review_comments = list(reviews), review_comments or {}
        self.task_state, self.tasks_error, self.review_error = task_state, tasks_error, review_error
        self.writes = []

    def get(self, path):
        if path == f"/repos/{FORK}/pulls/1":
            return {**PR, "state": "open", "labels": [{"name": l} for l in self.labels]}
        if path == f"/repos/{UPSTREAM}/pulls/99":
            return {"head": {"sha": self.upstream_head or "s" * 40}}
        if "/actions/runs?" in path:
            status = "in_progress" if self.busy else "completed"
            # A finished code review run is newer than the coding agent's run, and must be ignored.
            review_run = {"status": "completed", "created_at": "2026-12-08T00:00:00Z",
                          "path": "dynamic/agents/copilot-pull-request-reviewer"}
            agent_run = {"status": status, "created_at": self.run_created, "path": "dynamic/copilot-swe-agent/copilot"}
            return {"workflow_runs": [review_run, agent_run]}
        if path.startswith(f"/agents/repos/{FORK}/tasks/"):
            return {"state": self.task_state}
        if path == f"/repos/{ISSUES}/issues/7":
            return {"number": 7, "body": ISSUE_BODY}
        if path == f"/repos/{FORK}/git/commits/{HEAD}":
            return {"tree": {"sha": TREE}}
        if path.startswith(f"/repos/{FORK}/compare/"):
            return {"merge_base_commit": {"sha": BASE}, "files": self.files}
        if path.startswith(f"/repos/{FORK}/git/ref/"):
            if not self.ref_exists:
                raise pv.GitHubError("not found", 404)
            return {}
        if path.startswith(f"/repos/{UPSTREAM}/pulls?"):
            return [self.upstream] if self.upstream else []
        if path.startswith("/search/issues"):
            return {"total_count": self.open}
        if path.startswith(f"/repos/{UPSTREAM}/commits/"):
            return {"statuses": self.statuses}
        raise AssertionError(f"unexpected GET {path}")

    def get_all(self, path):
        if path == f"/repos/{FORK}/issues/1/events":
            return self.events
        if path == f"/repos/{FORK}/pulls/1/reviews":
            return self.reviews
        if path.startswith(f"/repos/{FORK}/pulls/1/reviews/"):
            return self.review_comments.get(int(path.split("/")[7]), [])
        assert path == f"/repos/{FORK}/issues/1/comments", path
        return self.comments

    def graphql(self, query, **variables):
        nodes = [{"number": 7, "repository": {"nameWithOwner": ISSUES}}]
        return {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": nodes}}}}

    def write(self, method, path, body=None, fake=None):
        self.writes.append((method, path, body))
        if path == f"/agents/repos/{FORK}/tasks":
            if self.tasks_error:
                raise pv.GitHubError("refused", self.tasks_error)
            return {"id": "task-1", "state": "queued"}
        if path == f"/repos/{FORK}/pulls/1/copilot-code-review":
            if self.review_error:
                raise pv.GitHubError("refused", self.review_error)
            return {"state": "PENDING"}
        if path.endswith("/git/commits"):
            return {"sha": "s" * 40}
        if path == f"/repos/{UPSTREAM}/pulls":
            return {"number": 99, "html_url": "https://github.com/kubernetes/kubernetes/pull/99"}
        if path.startswith(f"/repos/{UPSTREAM}/issues/"):
            return {"created_at": "2026-12-07T01:00:00Z"}
        return {}

    def posted(self, path):
        return [b["body"] for m, p, b in self.writes if m == "POST" and p == path]

    def state(self):
        return json.loads(pv.MARKER_RE.search(self.posted(f"/repos/{FORK}/issues/1/comments")[-1]).group(1))


PR = {"number": 1, "title": "Fix it", "head": {"sha": HEAD, "ref": "copilot/fix", "repo": {"full_name": FORK}}}
TESTING = {"phase": "testing", "round": 1, "head": HEAD, "tree": TREE, "squash": "s" * 40, "upstream": 99,
           "upstream_url": "https://github.com/kubernetes/kubernetes/pull/99", "issue": 7,
           "tabs": ["windows-unit-master"], "jobs": {JOB: ["windows-unit-master"]},
           "requested": {JOB: "2026-12-07T01:00:00Z"}, "retests": {}}


class FakeNotifier:
    def __init__(self):
        self.bodies = []

    def write(self, method, path, body=None, fake=None):
        assert (method, path) == ("POST", f"/repos/{FORK}/issues/1/comments"), path
        self.bodies.append(body["body"])


def verifier(fake, notifier=None, review_rounds=0):
    # Code review is off unless a test turns it on, so the Prow tests start their round right away.
    v = pv.Verifier(fake, FORK, ISSUES, {"windows-unit-master": [JOB]}, "sig-windows-signal", UPSTREAM,
                    log=lambda *_: None, sleep=lambda *_: None, notifier=notifier, review_rounds=review_rounds)
    v.target_names = lambda issue, tabs: []  # reads TestGrid; tests of the message pass names directly
    return v


def at(text):
    return mock.patch.object(pv, "utc_now", return_value=pv.parse_iso(text))


NO_ERRORS = {"errors": [], "missing": []}
ALLOCATION = ("k8s.io/kubernetes/pkg/kubelet", "allocation")  # the issue's test package


def status(state, updated="2026-12-07T02:00:00Z"):
    return {"context": JOB, "state": state, "updated_at": updated, "target_url": f"{pv.PROW_VIEW}bucket/pr-logs/x/1"}


def failure(name, sig, classname="k8s.io/kubernetes/pkg/kubelet", tests=()):
    text = "".join(f"=== RUN   {t}\n    x_test.go:1: boom\n--- FAIL: {t} (0.00s)\n" for t in tests)
    return {"name": name, "classname": classname, "signature": sig, "excerpt": f"{name} failed", "text": text}


class HelpersTest(unittest.TestCase):
    def test_marker_from_other_users_is_ignored(self):
        comments = [marker_comment({"round": 1}), marker_comment({"round": 3}, login="mallory")]
        self.assertEqual(pv.parse_marker(comments, "me"), {"round": 1})

    def test_final_status_older_than_the_request_is_pending(self):
        requested = {JOB: "2026-12-07T01:00:00Z"}
        self.assertIsNone(pv.job_results([status("failure", "2026-12-06T23:00:00Z")], requested)[JOB])
        self.assertIsNone(pv.job_results([status("pending")], requested)[JOB])
        self.assertEqual(pv.job_results([status("success")], requested)[JOB]["state"], "success")

    def test_classify_splits_target_new_and_pre_existing(self):
        periodic = [failure("allocation", "aaaaaaaaaaaa"), failure("kubelet", "bbbbbbbbbbbb")]
        # The target still fails with different text, so its signature changed; it matches by test identity.
        pr = [failure("allocation", "cccccccccccc"), failure("kubelet", "dddddddddddd"), failure("cache", "eeeeeeeeeeee")]
        split, fixed = pv.classify(pr, periodic, {"aaaaaaaaaaaa"})
        self.assertEqual([[f["name"] for f in split[k]] for k in ("target", "pre-existing", "new")],
                         [["allocation"], ["kubelet"], ["cache"]])
        self.assertEqual(fixed, [])
        split, fixed = pv.classify([], periodic, {"aaaaaaaaaaaa"})
        self.assertEqual([f["name"] for f in fixed], ["allocation"])

    def test_only_plain_go_source_outside_tool_dirs_is_verifiable(self):
        files = [{"filename": "pkg/kubelet/a_test.go"}, {"filename": "hack/lib/util.go"},
                 {"filename": ".github/workflows/x.yml"}, {"filename": "pkg/x.go", "previous_filename": "build/x.sh"}]
        self.assertEqual(pv.unverifiable_files(files), ["hack/lib/util.go", ".github/workflows/x.yml", "build/x.sh"])

    def test_wip_title_counts_only_until_the_session_run_is_listed(self):
        wip = {**PR, "title": "[WIP] Fix it"}
        self.assertTrue(pv.Verifier.copilot_busy(wip, None))
        self.assertFalse(pv.Verifier.copilot_busy(wip, {"status": "completed"}))
        self.assertTrue(pv.Verifier.copilot_busy(PR, {"status": "in_progress"}))

    def test_a_new_test_failing_in_an_already_failing_package_is_new(self):
        periodic = [failure("kubelet", "b" * 12, tests=["TestOld"]), failure("allocation", "a" * 12, tests=["TestT"])]
        pr = [failure("kubelet", "c" * 12, tests=["TestOld", "TestNew"])]
        split, fixed = pv.classify(pr, periodic, {"a" * 12})
        self.assertEqual([f["test"] for f in split["pre-existing"]], ["TestOld"])
        self.assertEqual([f["test"] for f in split["new"]], ["TestNew"])
        self.assertIn("TestNew", split["new"][0]["excerpt"])
        self.assertNotIn("TestOld", split["new"][0]["excerpt"])
        self.assertEqual([f["test"] for f in fixed], ["TestT"])
        self.assertEqual(pv.display(fixed[0]), "`TestT` (pkg/kubelet/allocation)")
        split, fixed = pv.classify([failure("allocation", "d" * 12, tests=["TestT"])], periodic, {"a" * 12})
        self.assertEqual(([f["test"] for f in split["target"]], fixed), (["TestT"], []))

    def test_a_started_watcher_waits_for_a_new_copilot_pr(self):
        since, now = pv.parse_iso("2026-12-07T10:00:00Z"), pv.parse_iso("2026-12-07T10:20:00Z")
        old = {"created_at": "2026-12-06T09:00:00Z"}
        new = {"created_at": "2026-12-07T10:05:00Z"}
        self.assertTrue(pv.expecting_copilot([old], since, 30, now))
        self.assertFalse(pv.expecting_copilot([old, new], since, 30, now))
        self.assertFalse(pv.expecting_copilot([old], since, 15, now))
        self.assertFalse(pv.expecting_copilot([old], None, 30, now))

    def test_commit_message_is_built_from_facts(self):
        files = [{"filename": "pkg/kubelet/allocation/allocation_manager_test.go", "additions": 5, "deletions": 1}]
        target = {"name": "allocation", "classname": "k8s.io/kubernetes/pkg/kubelet",
                  "test": "TestRetryPendingAllocationsInfeasibleMetric"}
        message = pv.commit_message(FORK, 2, files, ["windows-unit-master"], "sig-windows-signal", [target])
        subject, _, body = message.partition("\n\n")
        self.assertEqual(subject, "Fix TestRetryPendingAllocationsInfeasibleMetric on Windows")
        for line in ("- pkg/kubelet/allocation/allocation_manager_test.go (+5 -1)",
                     "- TestRetryPendingAllocationsInfeasibleMetric (pkg/kubelet/allocation)",
                     "Failing in: https://testgrid.k8s.io/sig-windows-signal#windows-unit-master",
                     f"Fork PR: {FORK}#2", "rewrite it before review"):
            self.assertIn(line, body)
        # Long or non-Go test names fall back to the changed packages, and the subject stays short.
        many = [{**target, "test": f"TestLongWindowsResizeName{i}"} for i in range(3)]
        subject = pv.commit_message(FORK, 2, files, [], "d", many).splitlines()[0]
        self.assertEqual(subject, "Fix TestLongWindowsResizeName0 and 2 more on Windows")
        e2e = [{"name": "[sig-windows] Pods should run", "classname": "Kubernetes e2e suite"}]
        two = files + [{"filename": "test/e2e/windows/x.go"}]
        self.assertEqual(pv.commit_message(FORK, 2, two, [], "d", e2e).splitlines()[0],
                         "Fix Windows CI failures in 2 packages")
        for m in (message, pv.commit_message(FORK, 2, files, [], "d", many)):
            self.assertLessEqual(len(m.splitlines()[0]), pv.MAX_SUBJECT)
        # Prow's invalidcommitmsg plugin flags issue-closing keywords followed by a reference.
        closing = re.compile(r"(?i)((clos(?:e[sd]?))|(fix(?:(es|ed)?))|(resolv(?:e[sd]?)))[\s:]+(\w+/\w+)?#(\d+)")
        self.assertIsNone(closing.search(message))

    def test_titles_drop_copilot_and_fork_markers(self):
        for title in ("Fix it", "[WIP] Fix it", "[fork] Fix it", "[WIP] [fork] Fix it", "[fork][WIP]Fix it"):
            self.assertEqual(pv.fix_title(title), "Fix it")

    def test_jobs_cover_mapped_tabs_and_report_the_rest(self):
        tabs = pv.issue_tabs(ISSUE_BODY + " https://testgrid.k8s.io/sig-windows-signal#capz-windows-master-hyperv")
        jobs, unmapped = pv.jobs_for_tabs(tabs, {"windows-unit-master": [JOB]})
        self.assertEqual((jobs, unmapped), ({JOB: ["windows-unit-master"]}, ["capz-windows-master-hyperv"]))


class VerifierTest(unittest.TestCase):
    def setUp(self):
        # Prow and TestGrid reads. By default the issue's test, TestT in allocation, failed in the periodic build and
        # ran and passed in the presubmit.
        for name, value in (("presubmit_results", ([], {ALLOCATION}, NO_ERRORS)),
                            ("periodic_failures", ([failure("allocation", "a" * 12, tests=["TestT"])], [], []))):
            patcher = mock.patch.object(pv, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_new_pr_gets_one_squashed_commit_and_a_quiet_upstream_draft(self):
        fake = FakeGitHub()
        verifier(fake).handle(PR)
        commit = next(b for m, p, b in fake.writes if p == f"/repos/{FORK}/git/commits")
        self.assertEqual((commit["tree"], commit["parents"]), (TREE, [BASE]))
        self.assertNotIn("Co-authored-by", commit["message"])
        self.assertTrue(commit["message"].startswith("pkg/kubelet/allocation: fix Windows CI failure\n"))
        self.assertIn(("POST", f"/repos/{FORK}/git/refs", {"ref": f"refs/heads/{pv.VERIFY_PREFIX}1", "sha": "s" * 40}),
                      fake.writes)
        draft = next(b for m, p, b in fake.writes if p == f"/repos/{UPSTREAM}/pulls")
        self.assertEqual(draft["title"], "Fix it")
        self.assertIn(("PATCH", f"/repos/{FORK}/pulls/1", {"title": "[fork] Fix it"}), fake.writes)
        self.assertTrue(draft["draft"])
        self.assertEqual(draft["head"], f"me:{pv.VERIFY_PREFIX}1")
        for line in ("/uncc", "/hold", "assistance of generative AI"):
            self.assertIn(line, draft["body"])
        self.assertEqual(fake.posted(f"/repos/{UPSTREAM}/issues/99/comments"), [f"/test {JOB}"])
        self.assertEqual((fake.state()["phase"], fake.state()["round"]), ("testing", 1))

    def test_watch_continues_only_while_copilot_or_prow_has_work(self):
        fake = FakeGitHub()
        v = verifier(fake)
        v.handle(PR)
        self.assertTrue(v.waiting)
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("pending")])
        v = verifier(fake)
        with at("2026-12-07T01:30:00Z"):
            v.handle(PR)
        self.assertTrue(v.waiting)
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("success")])
        v = verifier(fake)
        v.handle(PR)
        self.assertFalse(v.waiting)

    def test_pr_without_changes_is_not_sent_upstream(self):
        fake = FakeGitHub(files=[])
        self.assertIn("no code changes", verifier(fake).handle(PR))
        self.assertEqual(fake.writes, [])

    def test_busy_copilot_and_full_upstream_queue_wait(self):
        fake = FakeGitHub(busy=True)
        self.assertIn("Copilot is working", verifier(fake).handle(PR))
        self.assertEqual(fake.writes, [])
        fake = FakeGitHub(open_drafts=pv.MAX_OPEN)
        verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "queued")
        self.assertFalse(any(p == f"/repos/{UPSTREAM}/pulls" for _, p, _ in fake.writes))
        fake.comments = [marker_comment(fake.state())]
        fake.writes = []
        self.assertEqual(verifier(fake).handle(PR), "#1: queued")
        self.assertEqual(fake.writes, [])

    def test_pass_labels_the_pr_and_reports_on_the_issue(self):
        fake, bot = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("success")]), FakeNotifier()
        verifier(fake, bot).handle(PR)
        self.assertEqual(len(bot.bodies), 1)
        self.assertTrue(bot.bodies[0].startswith("@me ✅"))
        self.assertIn(("POST", f"/repos/{FORK}/issues/1/labels", {"labels": ["prow-verified"]}), fake.writes)
        self.assertEqual(len(fake.posted(f"/repos/{ISSUES}/issues/7/comments")), 1)
        self.assertEqual(fake.state()["phase"], "passed")

    def test_target_still_failing_goes_back_to_copilot(self):
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        periodic = [failure("allocation", "aaaaaaaaaaaa"), failure("kubelet", "bbbbbbbbbbbb")]
        with mock.patch.object(pv, "presubmit_results", return_value=([failure("allocation", "aaaaaaaaaaaa")], {ALLOCATION}, {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
            verifier(fake).handle(PR)
        body = fake.posted(f"/repos/{FORK}/issues/1/comments")[-1]
        self.assertNotIn("@copilot", body)
        self.assertIn("**Still failing**", body)
        task = next(b for m, p, b in fake.writes if p == f"/agents/repos/{FORK}/tasks")
        self.assertEqual((task["model"], task["head_ref"], task["base_ref"]), (pv.CODING_MODEL, "copilot/fix", pv.BASE_BRANCH))
        self.assertIn("**Still failing**", task["prompt"])
        self.assertEqual((fake.state()["phase"], fake.state()["task"]), ("fixing", "task-1"))
        # Without the agent tasks API, an @copilot comment still reaches Copilot, on the Auto model.
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")], tasks_error=403)
        with mock.patch.object(pv, "presubmit_results", return_value=([failure("allocation", "aaaaaaaaaaaa")], {ALLOCATION}, {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
            verifier(fake).handle(PR)
        comments = fake.posted(f"/repos/{FORK}/issues/1/comments")
        self.assertTrue(comments[0].startswith("@copilot The SIG Windows presubmits"))
        self.assertIn("Auto model", comments[1])
        self.assertIsNone(fake.state()["task"])

    def test_only_pre_existing_failures_count_as_a_pass(self):
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        periodic = [failure("allocation", "a" * 12, tests=["TestT"]), failure("kubelet", "b" * 12, tests=["TestOld"])]
        with mock.patch.object(pv, "presubmit_results", return_value=([failure("kubelet", "b" * 12, tests=["TestOld"])], {ALLOCATION}, {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
            verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "passed")
        body = fake.posted(f"/repos/{FORK}/issues/1/comments")[-1]
        for text in (f"`{JOB}` still fails (❌ upstream)", "1 test that also fails in the latest periodic build", "`TestOld` (pkg/kubelet/kubelet)",
                     "Fixed: `TestT`"):
            self.assertIn(text, body)

    def test_a_pass_needs_proof_that_the_target_ran(self):
        # A green e2e job that skipped the target, or a periodic build that no longer fails, proves nothing.
        for passed, periodic, reason in (
                (set(), None, "didn't run `TestT` (pkg/kubelet/allocation)"),
                ({ALLOCATION}, [], "no longer shows this issue's failures")):
            fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("success")])
            with mock.patch.object(pv, "presubmit_results", return_value=([], passed, NO_ERRORS)):
                if periodic is not None:
                    with mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
                        verifier(fake).handle(PR)
                else:
                    verifier(fake).handle(PR)
            self.assertEqual(fake.state()["phase"], "needs-human")
            self.assertIn(reason, fake.posted(f"/repos/{FORK}/issues/1/comments")[-1])
        # A unit target counts as run when its package failed only because of another, pre-existing test.
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        package = failure("allocation", "c" * 12, tests=["TestOld"])
        package["text"] = "=== RUN   TestT\n--- PASS: TestT (0.00s)\n" + package["text"]
        periodic = [failure("allocation", "a" * 12, tests=["TestT"]), failure("allocation", "b" * 12, tests=["TestOld"])]
        with mock.patch.object(pv, "presubmit_results", return_value=([package], set(), NO_ERRORS)), \
                mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
            verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "passed")

    def test_failure_on_the_last_round_needs_a_human(self):
        state = {**TESTING, "round": pv.MAX_ROUNDS}
        fake, bot = FakeGitHub(comments=[marker_comment(state)], statuses=[status("failure")]), FakeNotifier()
        with mock.patch.object(pv, "presubmit_results", return_value=([failure("cache", "eeeeeeeeeeee")], {ALLOCATION}, {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=([], [], [])):
            verifier(fake, bot).handle(PR)
        self.assertTrue(bot.bodies[0].startswith("@me ⛔"))
        self.assertIn(("POST", f"/repos/{FORK}/issues/1/labels", {"labels": ["needs-human"]}), fake.writes)
        self.assertEqual(fake.state()["phase"], "needs-human")
        self.assertFalse(any(p == f"/repos/{UPSTREAM}/pulls" for _, p, _ in fake.writes))

    def test_job_without_test_results_is_rerun_once(self):
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        no_tests = mock.patch.object(pv, "presubmit_results", return_value=([], {ALLOCATION}, {"errors": [], "missing": []}))
        with no_tests:
            verifier(fake).handle(PR)
        self.assertEqual(fake.posted(f"/repos/{UPSTREAM}/issues/99/comments"), [f"/test {JOB}"])
        state = fake.state()
        self.assertEqual(state["retests"], {JOB: 1})
        fake = FakeGitHub(comments=[marker_comment(state)], statuses=[status("failure", "2026-12-07T03:00:00Z")])
        with no_tests:
            verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "needs-human")

    def test_new_head_with_the_same_tree_is_not_retested(self):
        fake = FakeGitHub(comments=[marker_comment({**TESTING, "phase": "passed", "head": "o" * 40})])
        verifier(fake).handle(PR)
        self.assertEqual(fake.posted(f"/repos/{UPSTREAM}/issues/99/comments"), [])
        self.assertEqual((fake.state()["phase"], fake.state()["head"]), ("passed", HEAD))


    def test_reused_draft_gets_tests_only_after_it_shows_the_new_commit(self):
        upstream = {"number": 99, "state": "open", "html_url": TESTING["upstream_url"], "title": "Old title"}
        state = {**TESTING, "phase": "fixing", "head": "o" * 40, "tree": "u" * 40}
        fake = FakeGitHub(comments=[marker_comment(state)], upstream=upstream, ref_exists=True, upstream_head="o" * 40)
        verifier(fake).handle(PR)
        self.assertIn(("PATCH", f"/repos/{FORK}/git/refs/heads/{pv.VERIFY_PREFIX}1", {"sha": "s" * 40, "force": True}),
                      fake.writes)
        self.assertEqual(fake.posted(f"/repos/{UPSTREAM}/issues/99/comments"), [])
        self.assertIn(("PATCH", f"/repos/{UPSTREAM}/pulls/99", {"title": "Fix it"}), fake.writes)
        self.assertEqual((fake.state()["phase"], fake.state()["round"]), ("pushed", 2))
        fake = FakeGitHub(comments=[marker_comment(fake.state())])
        verifier(fake).handle(PR)
        self.assertEqual(fake.posted(f"/repos/{UPSTREAM}/issues/99/comments"), [f"/test {JOB}"])
        self.assertEqual(fake.state()["phase"], "testing")

    def test_unreadable_results_are_retried_before_anyone_is_told(self):
        read_error = {"errors": ["JUnit junit_02.xml: HTTP 503"], "missing": []}
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        with mock.patch.object(pv, "presubmit_results", return_value=([failure("kubelet", "b" * 12)], {ALLOCATION}, read_error)):
            with at("2026-12-07T03:00:00Z"):
                self.assertIn("retrying", verifier(fake).handle(PR))
            self.assertEqual(fake.writes, [])
            with at("2026-12-07T05:00:00Z"):
                verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "needs-human")
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        with mock.patch.object(pv, "presubmit_results", return_value=([failure("kubelet", "b" * 12)], {ALLOCATION}, NO_ERRORS)), \
                mock.patch.object(pv, "periodic_failures", return_value=([], ["TestGrid summary: timed out"], [])), \
                at("2026-12-07T03:00:00Z"):
            self.assertIn("retrying", verifier(fake).handle(PR))
        self.assertEqual(fake.writes, [])

    def test_a_new_round_clears_the_verified_label(self):
        state = {**TESTING, "phase": "passed", "head": "o" * 40, "tree": "u" * 40}
        upstream = {"number": 99, "state": "open", "html_url": TESTING["upstream_url"]}
        fake = FakeGitHub(comments=[marker_comment(state)], upstream=upstream, ref_exists=True, labels=["prow-verified"])
        verifier(fake).handle(PR)
        self.assertIn(("DELETE", f"/repos/{FORK}/issues/1/labels/prow-verified", None), fake.writes)

    def test_copilot_session_without_new_code_hands_over(self):
        state = {**TESTING, "phase": "fixing", "feedback_at": "2026-12-07T03:00:00Z"}
        fake = FakeGitHub(comments=[marker_comment(state)], run_created="2026-12-07T02:00:00Z")
        with at("2026-12-07T04:00:00Z"):
            self.assertEqual(verifier(fake).handle(PR), "#1: waiting for Copilot")
        fake = FakeGitHub(comments=[marker_comment(state)], run_created="2026-12-07T03:05:00Z")
        verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "needs-human")
        # With an agent task, its state decides, even where the run alone would say the session ended.
        tasked = {**state, "task": "task-1"}
        fake = FakeGitHub(comments=[marker_comment(tasked)], task_state="in_progress", run_created="2026-12-07T03:05:00Z")
        with at("2026-12-07T04:00:00Z"):
            self.assertEqual(verifier(fake).handle(PR), "#1: waiting for Copilot")
        fake = FakeGitHub(comments=[marker_comment(tasked)], task_state="completed")
        with at("2026-12-07T04:00:00Z"):
            verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "needs-human")
        self.assertIn("ended its session", fake.posted(f"/repos/{FORK}/issues/1/comments")[-1])

    def test_drafts_opened_in_this_run_count_toward_the_limit(self):
        fake = FakeGitHub(open_drafts=pv.MAX_OPEN - 1)
        v = verifier(fake)
        v.handle(PR)
        self.assertEqual(fake.state()["phase"], "testing")
        self.assertFalse(v.can_open_draft())

    def test_network_errors_become_github_errors(self):
        with mock.patch.object(pv.urllib.request, "urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(pv.GitHubError):
                pv.GitHub("t").get("/user")

    def test_new_code_is_reviewed_before_its_prow_round(self):
        fake = FakeGitHub()
        v = verifier(fake, review_rounds=3)
        v.handle(PR)
        self.assertIn(("POST", f"/repos/{FORK}/pulls/1/copilot-code-review", {"review_effort": "balanced"}), fake.writes)
        self.assertFalse(any(p.startswith(f"/repos/{UPSTREAM}/") for _, p, _ in fake.writes))
        reviewing = fake.state()
        self.assertEqual((reviewing["phase"], reviewing["reviews"], reviewing["reviewed_tree"]), ("reviewing", 1, TREE))
        self.assertTrue(v.waiting)
        # An older Copilot review doesn't count; a new one without comments lets the round start.
        old = {"id": 4, "user": {"login": pv.REVIEWER}}
        fake = FakeGitHub(comments=[marker_comment({**reviewing, "review_after": 4})], reviews=[old])
        self.assertIn("waiting for Copilot code review", verifier(fake, review_rounds=3).handle(PR))
        fake = FakeGitHub(comments=[marker_comment(reviewing)], reviews=[old, {"id": 5, "user": {"login": pv.REVIEWER}}])
        verifier(fake, review_rounds=3).handle(PR)
        self.assertEqual(fake.posted(f"/repos/{UPSTREAM}/issues/99/comments"), [f"/test {JOB}"])
        self.assertEqual((fake.state()["phase"], fake.state()["reviews"]), ("testing", 1))

    def test_review_comments_go_to_copilot_with_the_pinned_model(self):
        reviewing = {"phase": "reviewing", "head": HEAD, "issue": 7, "reviews": 1, "reviewed_tree": TREE,
                     "review_after": 0, "review_requested_at": "2026-12-07T00:00:00Z", "open_review": []}
        comment = {"path": "pkg/a_test.go", "line": 3, "body": "Compare against strconv.Quote(path).",
                   "html_url": "https://github.com/me/kubernetes/pull/1#discussion_r1"}
        review = {"id": 5, "user": {"login": pv.REVIEWER}}
        fake = FakeGitHub(comments=[marker_comment(reviewing)], reviews=[review], review_comments={5: [comment]})
        verifier(fake, review_rounds=3).handle(PR)
        task = next(b for m, p, b in fake.writes if p == f"/agents/repos/{FORK}/tasks")
        self.assertEqual((task["model"], task["head_ref"]), (pv.CODING_MODEL, "copilot/fix"))
        for text in ("`pkg/a_test.go:3`", "strconv.Quote", "review 1 of 3"):
            self.assertIn(text, task["prompt"])
        self.assertNotIn("@copilot", fake.posted(f"/repos/{FORK}/issues/1/comments")[-1])
        addressing = fake.state()
        self.assertEqual((addressing["phase"], addressing["task"]), ("addressing-review", "task-1"))
        self.assertFalse(any(p.startswith(f"/repos/{UPSTREAM}/") for _, p, _ in fake.writes))
        # Copilot replied without changing the code: the code goes to Prow and the comment is left for the human.
        fake = FakeGitHub(comments=[marker_comment(addressing)], task_state="completed")
        verifier(fake, review_rounds=3).handle(PR)
        tested = fake.state()
        self.assertEqual((tested["phase"], tested["open_review"]), ("testing", [comment["html_url"]]))
        fake = FakeGitHub(comments=[marker_comment(tested)], statuses=[status("success")])
        verifier(fake, review_rounds=3).handle(PR)
        passed = fake.posted(f"/repos/{FORK}/issues/1/comments")[-1]
        self.assertIn("without changing the code", passed)
        self.assertIn(comment["html_url"], passed)
        # New code after the feedback is reviewed again.
        fake = FakeGitHub(comments=[marker_comment({**addressing, "head": "o" * 40, "reviewed_tree": "u" * 40})])
        verifier(fake, review_rounds=3).handle(PR)
        self.assertEqual((fake.state()["phase"], fake.state()["reviews"]), ("reviewing", 2))

    def test_review_is_skipped_when_used_up_or_unavailable(self):
        fake = FakeGitHub(comments=[marker_comment({"reviews": 3, "reviewed_tree": "u" * 40})])
        verifier(fake, review_rounds=3).handle(PR)
        self.assertEqual(fake.state()["phase"], "testing")
        self.assertFalse(any(p.endswith("/copilot-code-review") for _, p, _ in fake.writes))
        fake = FakeGitHub(review_error=422)
        verifier(fake, review_rounds=3).handle(PR)
        self.assertEqual(fake.state()["phase"], "testing")
        self.assertIn("unavailable", fake.state()["review_note"])
        fake = FakeGitHub(review_error=409)  # already pending: wait for that one
        verifier(fake, review_rounds=3).handle(PR)
        self.assertEqual(fake.state()["phase"], "reviewing")
        late = {"phase": "reviewing", "head": HEAD, "issue": 7, "reviews": 1, "reviewed_tree": TREE,
                "review_after": 0, "review_requested_at": "2026-12-07T00:00:00Z"}
        fake = FakeGitHub(comments=[marker_comment(late)])
        with at("2026-12-07T00:31:00Z"):
            verifier(fake, review_rounds=3).handle(PR)
        self.assertEqual(fake.state()["phase"], "testing")
        self.assertIn("didn't finish", fake.state()["review_note"])
        # A later review replaces the note, so the pass comment doesn't claim that reviewed code went unreviewed.
        fake = FakeGitHub(comments=[marker_comment({**fake.state(), "head": "o" * 40, "phase": "fixing",
                                                    "reviewed_tree": "u" * 40, "tree": "u" * 40})])
        verifier(fake, review_rounds=3).handle(PR)
        self.assertEqual(fake.state()["phase"], "reviewing")
        self.assertNotIn("review_note", fake.state())

    def test_reset_replaces_a_closed_draft_even_after_a_review(self):
        closed = {"number": 99, "state": "closed", "html_url": TESTING["upstream_url"], "title": "Fix it"}
        fake = FakeGitHub(comments=[marker_comment({**TESTING, "phase": "upstream-closed"})], upstream=closed)
        verifier(fake, review_rounds=3).handle(PR, reset=True)
        reviewing = fake.state()
        self.assertEqual((reviewing["phase"], reviewing["replace_draft"]), ("reviewing", 99))
        # The next pass has no reset; the clean review still leads to a new draft instead of stopping.
        fake = FakeGitHub(comments=[marker_comment(reviewing)], upstream=closed,
                          reviews=[{"id": 5, "user": {"login": pv.REVIEWER}}])
        verifier(fake, review_rounds=3).handle(PR)
        self.assertTrue(any(m == "POST" and p == f"/repos/{UPSTREAM}/pulls" for m, p, _ in fake.writes))
        self.assertEqual(fake.state()["phase"], "testing")


    def test_non_go_change_goes_to_a_human_unless_the_owner_allows_it(self):
        workflow = [{"filename": ".github/workflows/oops.yml"}]
        fake = FakeGitHub(files=workflow)
        verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "needs-human")
        self.assertFalse(any(p.startswith(f"/repos/{UPSTREAM}/") or p.endswith("/git/commits") for _, p, _ in fake.writes))
        labeled = lambda login: {"event": "labeled", "label": {"name": pv.ANY_FILES_LABEL}, "actor": {"login": login}}
        fake = FakeGitHub(files=workflow, labels=[pv.ANY_FILES_LABEL], events=[labeled("mallory")])
        verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "needs-human")
        fake = FakeGitHub(files=workflow, labels=[pv.ANY_FILES_LABEL], events=[labeled("me")])
        verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "testing")


if __name__ == "__main__":
    unittest.main()
