"""itm report and itm autopilot report: what was not right but did not stop
the session, recorded without network, and the summary that groups it (#156)."""
import json
import os
import time
from unittest import mock

from issue_to_merge import reports
from issue_to_merge.agents import SESSION_VARIABLE
from issue_to_merge.autopilot import summary as autopilot_summary

from .fakegithub import REPO, GitHubCase


class ReportTest(GitHubCase):
    def session(self, value="%s@7" % REPO):
        env = {k: v for k, v in os.environ.items() if k != SESSION_VARIABLE}
        if value:
            env[SESSION_VARIABLE] = value
        return mock.patch.dict(os.environ, env, clear=True)

    def logged(self):
        path = reports.log_file(self.root)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_a_session_reports_and_goes_on(self):
        with self.session():
            code, out, err = self.itm("autopilot", "report", "7", "a test\nhad to run  twice")
        self.assertEqual(code, 0, err)
        self.assertIn("Go on with the work", out)
        [row] = self.logged()
        self.assertEqual(row["repo"], REPO)
        self.assertEqual(row["number"], 7)
        self.assertEqual(row["session"], "autopilot")
        self.assertEqual(row["text"], "a test had to run twice")
        self.assertTrue(row["version"])
        self.assertTrue(row["when"].endswith("Z"))
        self.assertIsInstance(row["at"], float)
        # No network: no label, no comment, not even a read.
        self.assertEqual(self.gh_server.requests, [])

    def test_itm_report_in_a_session_is_the_sessions(self):
        with self.session():
            code, _, err = self.itm("report", "a file that should be there is not")
        self.assertEqual(code, 0, err)
        self.assertEqual([(row["repo"], row["number"], row["session"]) for row in self.logged()],
                         [(REPO, 7, "autopilot")])

    def test_a_session_reports_only_on_its_own_issue_and_repo(self):
        with self.session():
            self.assertEqual(self.itm("autopilot", "report", "8", "odd")[0], 1)
            code, _, err = self.itm("report", "odd", "--repo", "other@7")
            self.assertEqual(code, 1)
            self.assertIn("does not report on other", err)
            code, _, err = self.itm("autopilot", "report", "7", "odd", "--repo", "%s@8" % REPO)
            self.assertEqual(code, 1)
        self.assertEqual(self.logged(), [])

    def test_a_manual_session(self):
        with self.session(None):
            code, out, err = self.itm("report", "the CI gave no runs twice", "--repo", "app@42")
            self.assertEqual(code, 0, err)
            code, _, err = self.itm("report", "the token answered 401 once")
            self.assertEqual(code, 0, err)
            code, _, err = self.itm("autopilot", "report", "9", "a tool failed silently", "--repo", "app")
            self.assertEqual(code, 0, err)
            code, _, err = self.itm("autopilot", "report", "9", "no repo")
            self.assertEqual(code, 1)
            self.assertIn("--repo", err)
        self.assertEqual([(row["repo"], row["number"], row["session"]) for row in self.logged()],
                         [("app", 42, "manual"), (None, None, "manual"), ("app", 9, "manual")])
        self.assertIn("app#42 (manual)", out)
        self.assertEqual(self.gh_server.requests, [])

    def test_a_report_that_breaks_the_policy_is_not_recorded(self):
        token = "ghp_" + "a" * 36
        with self.session():
            code, _, err = self.itm("autopilot", "report", "7", "the token %s answered 401" % token)
        self.assertEqual(code, 1)
        self.assertIn("nothing was recorded", err)
        self.assertNotIn(token, err)
        self.assertEqual(self.logged(), [])

    def test_a_credential_cut_at_the_limit_is_still_refused(self):
        token = "ghp_" + "a" * 36
        text = "word " * ((reports.LIMIT - 20) // 5) + token
        with self.session():
            code, _, err = self.itm("autopilot", "report", "7", text)
        self.assertEqual(code, 1)
        self.assertIn("nothing was recorded", err)
        self.assertEqual(self.logged(), [])

    def test_a_malformed_session_mark_is_refused(self):
        with self.session("not a mark"):
            code, _, err = self.itm("report", "odd")
        self.assertEqual(code, 1)
        self.assertIn("ITM_AUTOPILOT_SESSION", err)
        self.assertEqual(self.logged(), [])

    def test_the_help_of_both_commands(self):
        for args in (("report", "--help"), ("autopilot", "report", "--help")):
            code, out, _ = self.itm(*args)
            self.assertEqual(code, 0)
            self.assertIn("a test that had to be run twice", " ".join(out.split()))

    def test_an_empty_report_or_a_bad_repo_is_refused(self):
        with self.session(None):
            self.assertEqual(self.itm("report", "  \n ")[0], 1)
            self.assertEqual(self.itm("report", "odd", "--repo", "../x")[0], 1)
            self.assertEqual(self.itm("report", "odd", "--repo", "app@0")[0], 1)
            self.assertEqual(self.itm("autopilot", "report", "x", "odd")[0], 1)
        self.assertEqual(self.logged(), [])

    def test_a_long_report_is_cut(self):
        with self.session():
            self.assertEqual(self.itm("autopilot", "report", "7", "x" * 1000)[0], 0)
        self.assertEqual(len(self.logged()[0]["text"]), reports.LIMIT)


class SummaryTest(GitHubCase):
    def add(self, text, repo="demo", number=7, session="autopilot", at=None):
        path = reports.log_file(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.time() if at is None else at, "repo": repo, "number": number,
                                     "session": session, "text": text}) + "\n")

    def test_the_same_thing_across_sessions_is_grouped(self):
        self.add("The runner took 9 min to start.", number=7)
        self.add("the runner took 12  min to start", number=9)
        self.add("the runner took 3 min to start", number=9)
        self.add("the runner took 4 min to start", repo="app", number=2, session="manual")
        self.add("a seed file was missing", number=8)
        self.add("an old thing", number=3, at=time.time() - 30 * 86400)
        with open(str(reports.log_file(self.root)), "a", encoding="utf-8") as handle:
            handle.write("not json\n" + json.dumps({"at": time.time(), "text": "  "}) + "\n")
        lines = []
        autopilot_summary.summary(self.root, 7, out=lines.append)
        self.assertIn("The autopilot did nothing in the last 7 days.", lines)
        self.assertIn("Reported without stopping (written by the sessions, data): 5 reports from 4 sessions.",
                      lines)
        self.assertIn("  4x demo#7, demo#9, app#2 (manual) - the runner took 4 min to start", lines)
        self.assertIn("  1x demo#8 - a seed file was missing", lines)
        self.assertLess(lines.index("  4x demo#7, demo#9, app#2 (manual) - the runner took 4 min to start"),
                        lines.index("  1x demo#8 - a seed file was missing"))
        self.assertFalse(any("old thing" in line for line in lines))

    def test_without_reports_the_summary_says_nothing_of_them(self):
        lines = []
        autopilot_summary.summary(self.root, 7, out=lines.append)
        self.assertFalse(any("Reported" in line for line in lines))

    def test_who(self):
        self.assertEqual(reports.who({"session": "manual"}), "manual")
        self.assertEqual(reports.who({"session": "autopilot", "repo": "octo-org/demo", "number": 4}), "demo#4")
        self.assertEqual(reports.who({"session": "manual", "repo": "app", "number": True}), "app (manual)")
