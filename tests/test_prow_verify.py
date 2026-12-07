import importlib.util
import json
import pathlib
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
                 fixes=None, blocker_state="open", merge="merged", fix_files=None):
        self.comments, self.busy, self.open = list(comments), busy, open_drafts
        self.upstream, self.statuses, self.ref_exists = upstream, list(statuses), ref_exists
        self.labels, self.upstream_head, self.run_created = list(labels), upstream_head, run_created
        self.files = files if files is not None else [{"filename": "pkg/kubelet/allocation/a_test.go"}]
        self.events = list(events)
        self.fixes, self.blocker_state, self.merge = fixes or {}, blocker_state, merge
        self.fix_files = fix_files or {}
        self.reads = []
        self.writes = []

    def get(self, path):
        self.reads.append(path)
        if path == f"/repos/{FORK}/pulls/1":
            return {**PR, "state": "open", "labels": [{"name": l} for l in self.labels]}
        if path == f"/repos/{UPSTREAM}/pulls/99":
            return {"head": {"sha": self.upstream_head or "s" * 40}}
        if "/actions/runs?" in path:
            status = "in_progress" if self.busy else "completed"
            return {"workflow_runs": [{"status": status, "created_at": self.run_created}]}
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
            if "sigwin-verify" in pv.urllib.parse.unquote(path):
                return {"total_count": self.open}
            query = pv.urllib.parse.unquote(path)
            return {"items": [{"number": n} for t, ns in self.fixes.items() if f'"{t}"' in query for n in ns]}
        if path.startswith(f"/repos/{UPSTREAM}/pulls/") and "/files" in path:
            number = int(path.split("/")[5])
            return [{"filename": f} for f in self.fix_files.get(number, ["pkg/kubelet/kubelet/fix.go"])]
        if path.startswith(f"/repos/{UPSTREAM}/pulls/"):
            return {"state": self.blocker_state}
        if path.startswith(f"/repos/{UPSTREAM}/commits/"):
            return {"statuses": self.statuses}
        raise AssertionError(f"unexpected GET {path}")

    def get_all(self, path):
        if path == f"/repos/{FORK}/issues/1/events":
            return self.events
        assert path == f"/repos/{FORK}/issues/1/comments", path
        return self.comments

    def graphql(self, query, **variables):
        nodes = [{"number": 7, "repository": {"nameWithOwner": ISSUES}}]
        return {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": nodes}}}}

    def write(self, method, path, body=None, fake=None):
        self.writes.append((method, path, body))
        if path == f"/repos/{FORK}/merges":
            if self.merge == "conflict":
                raise pv.GitHubError("conflict", 409)
            return {"sha": "m" * 40} if self.merge == "merged" else None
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


def verifier(fake, notifier=None):
    return pv.Verifier(fake, FORK, ISSUES, {"windows-unit-master": [JOB]}, "sig-windows-signal", UPSTREAM,
                       log=lambda *_: None, sleep=lambda *_: None, notifier=notifier)


def at(text):
    return mock.patch.object(pv, "utc_now", return_value=pv.parse_iso(text))


NO_ERRORS = {"errors": [], "missing": []}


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

    def test_titles_drop_copilot_and_fork_markers(self):
        for title in ("Fix it", "[WIP] Fix it", "[fork] Fix it", "[WIP] [fork] Fix it", "[fork][WIP]Fix it"):
            self.assertEqual(pv.fix_title(title), "Fix it")

    def test_jobs_cover_mapped_tabs_and_report_the_rest(self):
        tabs = pv.issue_tabs(ISSUE_BODY + " https://testgrid.k8s.io/sig-windows-signal#capz-windows-master-hyperv")
        jobs, unmapped = pv.jobs_for_tabs(tabs, {"windows-unit-master": [JOB]})
        self.assertEqual((jobs, unmapped), ({JOB: ["windows-unit-master"]}, ["capz-windows-master-hyperv"]))


class VerifierTest(unittest.TestCase):
    def test_new_pr_gets_one_squashed_commit_and_a_quiet_upstream_draft(self):
        fake = FakeGitHub()
        verifier(fake).handle(PR)
        commit = next(b for m, p, b in fake.writes if p == f"/repos/{FORK}/git/commits")
        self.assertEqual((commit["tree"], commit["parents"]), (TREE, [BASE]))
        self.assertNotIn("Co-authored-by", commit["message"])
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
        with mock.patch.object(pv, "presubmit_failures", return_value=([failure("allocation", "aaaaaaaaaaaa")],
                                                                       {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
            verifier(fake).handle(PR)
        body = fake.posted(f"/repos/{FORK}/issues/1/comments")[-1]
        self.assertTrue(body.startswith("@copilot "))
        self.assertIn("**Still failing**", body)
        self.assertEqual(fake.state()["phase"], "fixing")

    def run_failing_round(self, fake, pr_failures, periodic):
        with mock.patch.object(pv, "presubmit_failures", return_value=(pr_failures, {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
            return verifier(fake).handle(PR)

    def test_pre_existing_failures_must_be_fixed_too(self):
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        periodic = [failure("allocation", "a" * 12, tests=["TestT"]), failure("kubelet", "b" * 12, tests=["TestOld"])]
        self.run_failing_round(fake, [failure("kubelet", "b" * 12, tests=["TestOld"])], periodic)
        self.assertEqual(fake.state()["phase"], "fixing")
        body = fake.posted(f"/repos/{FORK}/issues/1/comments")[-1]
        for text in ("@copilot ", "Every requested job must pass", "**Also failing on `master`**", "`TestOld`",
                     "Fixed by this change: `TestT`"):
            self.assertIn(text, body)

    def test_failures_with_an_open_upstream_fix_block_instead_of_using_rounds(self):
        bot = FakeNotifier()
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")], fixes={"TestOld": [142372]})
        periodic = [failure("allocation", "a" * 12, tests=["TestT"]), failure("kubelet", "b" * 12, tests=["TestOld"])]
        with mock.patch.object(pv, "presubmit_failures", return_value=([failure("kubelet", "b" * 12, tests=["TestOld"])],
                                                                       {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=(periodic, [], [])):
            verifier(fake, bot).handle(PR)
        state = fake.state()
        self.assertEqual((state["phase"], state["blocking"], state["round"]), ("blocked-upstream", [142372], 1))
        self.assertEqual(state["blocked_tests"], ["`TestOld` (pkg/kubelet/kubelet)"])
        self.assertNotIn("@copilot", fake.posted(f"/repos/{FORK}/issues/1/comments")[-1])
        self.assertTrue(bot.bodies[0].startswith("@me ⏸"))
        # The same fix stays with Copilot when another failure is still its job.
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")], fixes={"TestOld": [142372]})
        pr = [failure("kubelet", "b" * 12, tests=["TestOld"]), failure("cache", "e" * 12, tests=["TestNew"])]
        self.run_failing_round(fake, pr, periodic)
        body = fake.posted(f"/repos/{FORK}/issues/1/comments")[-1]
        self.assertIn("**Leave these alone**", body)
        self.assertIn("kubernetes/kubernetes#142372", body)

    def test_only_prs_changing_the_test_package_count_as_fixes(self):
        periodic = [failure("allocation", "a" * 12, tests=["TestT"]), failure("kubelet", "b" * 12, tests=["TestOld"])]
        # Mentions the test but changes another package, like kubernetes/kubernetes#142372.
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")], fixes={"TestOld": [142372]},
                          fix_files={142372: ["pkg/kubelet/kubelet/userns/mapping.go"]})
        self.run_failing_round(fake, [failure("kubelet", "b" * 12, tests=["TestOld"])], periodic)
        self.assertEqual(fake.state()["phase"], "fixing")
        # A package-level failure without test names is never looked up by its package name.
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")], fixes={"kubelet": [1]})
        self.run_failing_round(fake, [failure("kubelet", "b" * 12)], [failure("kubelet", "b" * 12)])
        self.assertEqual(fake.state()["phase"], "fixing")
        self.assertFalse(any(p.startswith("/search/") for p in fake.reads))

    def test_a_test_that_blocked_once_goes_to_copilot_if_it_still_fails(self):
        state = {**TESTING, "blocked_tests": ["`TestOld` (pkg/kubelet/kubelet)"]}
        fake = FakeGitHub(comments=[marker_comment(state)], statuses=[status("failure")], fixes={"TestOld": [7]})
        periodic = [failure("allocation", "a" * 12, tests=["TestT"]), failure("kubelet", "b" * 12, tests=["TestOld"])]
        self.run_failing_round(fake, [failure("kubelet", "b" * 12, tests=["TestOld"])], periodic)
        self.assertEqual(fake.state()["phase"], "fixing")
        self.assertIn("**Also failing on `master`**", fake.posted(f"/repos/{FORK}/issues/1/comments")[-1])

    def test_a_transient_base_sync_error_leaves_the_pr_blocked_for_a_retry(self):
        blocked = {**TESTING, "phase": "blocked-upstream", "blocking": [142372]}
        fake = FakeGitHub(comments=[marker_comment(blocked)], blocker_state="closed")
        with mock.patch.object(pv.sync_fork_bases, "sync_fork", side_effect=pv.sync_fork_bases.ApiError(502, "bad")):
            fake.token = "t"
            with self.assertRaises(pv.sync_fork_bases.ApiError):
                verifier(fake).handle(PR)
        self.assertEqual(fake.writes, [])

    def test_blocked_pr_is_retested_on_the_new_base_once_upstream_fixes_close(self):
        blocked = {**TESTING, "phase": "blocked-upstream", "blocking": [142372], "round": pv.MAX_ROUNDS}
        fake = FakeGitHub(comments=[marker_comment(blocked)])
        self.assertIn("waiting for kubernetes/kubernetes#142372", verifier(fake).handle(PR))
        self.assertEqual(fake.writes, [])
        with mock.patch.object(pv.Verifier, "refresh_base", return_value=None):
            fake = FakeGitHub(comments=[marker_comment(blocked)], blocker_state="closed")
            verifier(fake).handle(PR)
            merge = next(b for m, p, b in fake.writes if p == f"/repos/{FORK}/merges")
            self.assertEqual((merge["base"], merge["head"]), ("copilot/fix", pv.BASE_BRANCH))
            self.assertEqual(fake.state()["phase"], "refreshing")
            # Copilot's branch now has the merge: the last round runs again instead of giving up.
            refreshing = {**fake.state(), "head": "o" * 40, "tree": "u" * 40}
            upstream = {"number": 99, "state": "open", "html_url": TESTING["upstream_url"], "title": "Fix it"}
            fake = FakeGitHub(comments=[marker_comment(refreshing)], upstream=upstream, ref_exists=True)
            verifier(fake).handle(PR)
            self.assertEqual((fake.state()["phase"], fake.state()["round"]), ("testing", pv.MAX_ROUNDS))
            fake = FakeGitHub(comments=[marker_comment(blocked)], blocker_state="closed", merge="conflict")
            verifier(fake).handle(PR)
            self.assertEqual(fake.state()["phase"], "needs-human")
            fake = FakeGitHub(comments=[marker_comment(blocked)], blocker_state="closed", merge="none")
            verifier(fake).handle(PR)
            self.assertEqual(fake.posted(f"/repos/{UPSTREAM}/issues/99/comments"), [f"/test {JOB}"])

    def test_failure_on_the_last_round_needs_a_human(self):
        state = {**TESTING, "round": pv.MAX_ROUNDS}
        fake, bot = FakeGitHub(comments=[marker_comment(state)], statuses=[status("failure")]), FakeNotifier()
        with mock.patch.object(pv, "presubmit_failures", return_value=([failure("cache", "eeeeeeeeeeee")],
                                                                       {"errors": [], "missing": []})), \
                mock.patch.object(pv, "periodic_failures", return_value=([], [], [])):
            verifier(fake, bot).handle(PR)
        self.assertTrue(bot.bodies[0].startswith("@me ⛔"))
        self.assertIn(("POST", f"/repos/{FORK}/issues/1/labels", {"labels": ["needs-human"]}), fake.writes)
        self.assertEqual(fake.state()["phase"], "needs-human")
        self.assertFalse(any(p == f"/repos/{UPSTREAM}/pulls" for _, p, _ in fake.writes))

    def test_job_without_test_results_is_rerun_once(self):
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        no_tests = mock.patch.object(pv, "presubmit_failures", return_value=([], {"errors": [], "missing": []}))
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
        with mock.patch.object(pv, "presubmit_failures", return_value=([failure("kubelet", "b" * 12)], read_error)):
            with at("2026-12-07T03:00:00Z"):
                self.assertIn("retrying", verifier(fake).handle(PR))
            self.assertEqual(fake.writes, [])
            with at("2026-12-07T05:00:00Z"):
                verifier(fake).handle(PR)
        self.assertEqual(fake.state()["phase"], "needs-human")
        fake = FakeGitHub(comments=[marker_comment(TESTING)], statuses=[status("failure")])
        with mock.patch.object(pv, "presubmit_failures", return_value=([failure("kubelet", "b" * 12)], NO_ERRORS)), \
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
