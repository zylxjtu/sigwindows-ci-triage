import datetime
import importlib.util
import pathlib
import sys
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("sigwin_status", SCRIPTS / "sigwin_status.py")
st = importlib.util.module_from_spec(spec)
spec.loader.exec_module(st)

NOW = datetime.datetime(2026, 12, 8, 18, 0, tzinfo=datetime.timezone.utc)


def issue(n, labels=(), copilot=False):
    return {"number": n, "title": f"[sigwin-ci] issue {n}", "html_url": f"i{n}", "updated_at": "2026-12-08T04:22:00Z",
            "labels": [{"name": l} for l in ("sigwin-ci", *labels)],
            "assignees": [{"login": "Copilot"}] if copilot else []}


def pr(n, issue_n, phase, state="OPEN", draft=None):
    return {"fork": "me/kubernetes", "number": n, "title": "t", "state": state, "url": f"p{n}", "updated": "",
            "issues": [issue_n], "phase": phase, "round": 1, "draft": draft}


def run(conclusion, event="schedule"):
    return {"id": 1, "html_url": "r", "created_at": "2026-12-08T04:17:00Z", "event": event, "status": "completed",
            "conclusion": conclusion}


class StatusTest(unittest.TestCase):
    def test_report_joins_issues_to_fixes_and_lists_what_needs_the_owner(self):
        data = {
            "open": [issue(2, ["fix-candidate", "ready-for-fix"], copilot=True), issue(3, ["upstream-fix"]),
                     issue(4, ["needs-human"]), issue(5, ["fix-candidate"], copilot=True)],
            "closed": [],
            "prs": [pr(7, 2, "passed", draft={"number": 99, "url": "d99", "open": True, "merged": False}),
                    pr(8, 3, "passed", draft={"number": 98, "url": "d98", "open": False, "merged": False}),
                    pr(9, 5, "needs-human")],
            "runs": {"Triage": [run("failure")]},
            "errors": [],
        }
        body = st.render(data, NOW)
        todo = body.split("## Open issues")[0]
        for text in ("Hand off upstream draft [#99](d99)", "Close [kubernetes#8](p8)", "Verification stopped on [kubernetes#9](p9)",
                     "1 issues labeled `needs-human`: [#4](i4)", "ended `failure`"):
            self.assertIn(text, todo)
        self.assertIn("| [#2](i2) issue 2 | `fix-candidate` `ready-for-fix` | ✔ | [kubernetes#7](p7) (open) "
                      "| ✅ passed, round 1 | [#99](d99) (open) |", body)
        self.assertIn("| [#4](i4) issue 4 | `needs-human` | – | – | – | – |", body)
        self.assertTrue(body.startswith(st.MARKER))

    def test_a_fork_with_actions_turned_off_needs_the_owner_until_a_run_starts_there(self):
        warning = ("Couldn't start the verification watcher in me/kubernetes: HTTP 422: "
                   "Actions has been disabled for this repository.")

        class Fake:
            def __init__(self, fork_run):
                self.fork_run = fork_run

            def get(self, path):
                if path.endswith("/jobs?per_page=50"):
                    return {"jobs": [{"check_run_url": "https://api.github.com/repos/me/t/check-runs/5"}]}
                if path.endswith("/check-runs/5/annotations"):
                    return [{"message": "unrelated"}, {"message": warning}]
                if path == "/repos/me/kubernetes/actions/runs?per_page=1":
                    return {"workflow_runs": [{"created_at": self.fork_run}]}
                raise AssertionError(path)

        runs = {"Triage": [{**run("success"), "created_at": "2026-12-09T01:17:03Z"}], "Fix": []}
        disabled = st.disabled_forks(Fake("2026-12-08T13:23:17Z"), "me/t", runs)
        self.assertEqual(disabled, {"me/kubernetes": "2026-12-09T01:17:03Z"})
        todo = st.needs_you({"prs": [], "open": [], "runs": runs, "disabled": disabled})
        self.assertIn("Actions are turned off on [me/kubernetes](https://github.com/me/kubernetes/actions)", todo[0])
        # A run in the fork after the warning means they're back on.
        self.assertEqual(st.disabled_forks(Fake("2026-12-09T19:36:51Z"), "me/t", runs), {})

    def test_skipped_fix_runs_are_dropped(self):
        class Fake:
            def get(self, path):
                return {"workflow_runs": [run("skipped", "issues"), run("success", "issues"), run("skipped", "issues")]}
        self.assertEqual([r["conclusion"] for r in st.workflow_runs(Fake(), "me/t", "fix.yml", 3)], ["success"])

    def test_ci_health_shows_the_saved_triage_table(self):
        tab = {"tab": "windows-unit-master", "priority": 1, "result": "failed", "latest_build": "213",
               "prow_url": "https://prow/213", "recent": "FFF", "passed": 976, "failed": 5, "skipped": 0, "total": 981,
               "outcome": "test_failures", "new": True, "errors": 0, "missing": 2}
        summary = {"generated_at": "2026-12-10T05:40:00Z", "run_url": "https://run/1", "clusters": 17, "tabs": [tab]}
        lines = st.ci_health(summary)
        body = "\n".join(lines)
        for text in ("As of [triage run](https://run/1) at 12-10 05:40 UTC",
                     "**SIG Windows CI: ✅ 0 passing, ❌ 1 failing (1 new to triage, 17 signature clusters)**",
                     "| ❌ failed | 1 | windows-unit-master | [213](https://prow/213) | `FFF` | 976 | 5 | 981 | test_failures | 0 | 2 |",
                     "<details><summary>Columns</summary>"):
            self.assertIn(text, body)
        self.assertIn("No triage run has saved a CI summary yet.", st.ci_health(None))
        # The collector saves exactly what the table needs, with errors and missing evidence as counts.
        saved = st.pv.collector.ci_summary([{**tab, "errors": ["a"], "missing": ["b", "c"], "file": "x"}], 17)
        self.assertEqual((saved["clusters"], saved["tabs"][0]["errors"], saved["tabs"][0]["missing"]), (17, 1, 2))
        self.assertNotIn("file", saved["tabs"][0])

    def test_refresh_rewrites_the_marked_issue_or_creates_one(self):
        class Fake:
            def __init__(self, existing):
                self.existing, self.writes = existing, []

            def get(self, path):
                if "labels=sigwin-status" in path:
                    return self.existing
                if "/actions/workflows/" in path:
                    return {"workflow_runs": []}
                if "/contents/" in path:
                    raise st.pv.GitHubError("not found", 404)
                return []

            def get_all(self, path):
                return []

            def graphql(self, query, **variables):
                return {"repository": {"pullRequests": {"nodes": []}}}

            def write(self, method, path, body=None, fake=None):
                self.writes.append((method, path))
                return {"html_url": "new"}

        fake = Fake([{"number": 1, "html_url": "x", "body": "someone else's issue"},
                     {"number": 12, "html_url": "s", "body": f"{st.MARKER}\nold"}])
        st.refresh(fake, "me/t", log=lambda *_: None)
        self.assertEqual(fake.writes, [("PATCH", "/repos/me/t/issues/12")])
        fake = Fake([])
        st.refresh(fake, "me/t", log=lambda *_: None)
        self.assertEqual(fake.writes, [("POST", "/repos/me/t/issues")])


if __name__ == "__main__":
    unittest.main()
