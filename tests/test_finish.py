"""itm autopilot finish: how a session ends, and its check on GitHub."""
import json
import os
from unittest import mock

from issue_to_merge import finish
from issue_to_merge.agents import SESSION_VARIABLE

from .fakegithub import BASE, OWNER, REPO, GitHubCase


class FinishTest(GitHubCase):
    def session(self, value="%s@7" % REPO):
        env = {k: v for k, v in os.environ.items() if k != SESSION_VARIABLE}
        if value:
            env[SESSION_VARIABLE] = value
        return mock.patch.dict(os.environ, env, clear=True)

    def record(self, number=7):
        path = finish.record_path(self.root, REPO, number)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def test_merged(self):
        with self.session():
            code, out, err = self.itm("autopilot", "finish", "7", "--merged", "#12")
        self.assertEqual(code, 0, err)
        self.assertIn("checks it on GitHub", out)
        self.assertEqual({k: v for k, v in self.record().items() if k != "at"},
                         {"repo": REPO, "issue": 7, "end": "merged", "pull_request": 12})
        self.assertNoWrites()
        self.assertEqual(self.gh_server.requests, [])

    def test_needs_person(self):
        with self.session():
            code, _, err = self.itm("autopilot", "finish", "7", "--needs-person", "the spec\nleaves  a choice open")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.record()["reason"], "the spec leaves a choice open")
        with self.session():
            code, _, err = self.itm("autopilot", "finish", "7", "--needs-person", "  ")
        self.assertEqual(code, 1)
        self.assertIn("needs the reason", err)

    def test_refused_outside_a_session(self):
        with self.session(None):
            code, _, err = self.itm("autopilot", "finish", "7", "--merged", "12")
        self.assertEqual(code, 1)
        self.assertIn("only for an autopilot session", err)
        self.assertIsNone(self.record())

    def test_refused_for_an_issue_that_is_not_the_sessions(self):
        with self.session():
            code, _, err = self.itm("autopilot", "finish", "8", "--merged", "12")
        self.assertEqual(code, 1)
        self.assertIn("finishes only its own issue", err)
        self.assertIsNone(self.record(8))

    def test_a_number_that_is_not_one(self):
        with self.session():
            for wrong in ("\u00b2", "0", "x"):
                code, _, err = self.itm("autopilot", "finish", wrong, "--merged", "12")
                self.assertEqual(code, 1, wrong)
                self.assertIn("Not a number", err)

    def test_one_end_and_only_one(self):
        with self.session():
            with mock.patch("sys.stderr"):
                code, _, _ = self.itm("autopilot", "finish", "7")
        self.assertEqual(code, 2)
        self.assertIsNone(self.record())


class VerifyTest(GitHubCase):
    def setUp(self):
        super().setUp()
        self.pull = {"number": 12, "merged": True, "base": {"ref": "main"}}
        self.issue = {"number": 7, "state": "closed"}
        self.routes[("GET", BASE)] = lambda q: (200, {"default_branch": "main"})
        self.routes[("GET", BASE + "/pulls/12")] = lambda q: (200, self.pull)
        self.routes[("GET", BASE + "/issues/7")] = lambda q: (200, self.issue)

    def verify(self, record=None):
        record = record or {"repo": REPO, "issue": 7, "end": "merged", "pull_request": 12}
        return finish.verify(self.gh_server.client(), OWNER, REPO, 7, record)

    def test_a_real_merge(self):
        self.assertEqual(self.verify(), ("merged", "pull request #12 merged", 12))
        self.assertNoWrites()

    def test_a_claimed_merge_that_is_not_one(self):
        self.pull["merged"] = False
        end, reason, _ = self.verify()
        self.assertEqual(end, "needs-person")
        self.assertIn("#12 is not merged", reason)
        self.pull = {"number": 12, "merged": True, "base": {"ref": "release"}}
        self.assertIn("into release", self.verify()[1])
        self.pull["base"]["ref"] = "main"
        self.issue["state"] = "open"
        self.assertEqual(self.verify()[:2], ("needs-person", "the session claimed a merge, but the issue #7 is "
                                                             "still open"))
        self.issue = {"number": 7, "state": "closed", "state_reason": "not_planned"}
        self.assertIn("closed as not_planned", self.verify()[1])
        self.issue["state_reason"] = "completed"
        self.assertEqual(self.verify()[0], "merged")

    def test_github_cannot_be_read(self):
        del self.routes[("GET", BASE + "/pulls/12")]
        end, reason, _ = self.verify()
        self.assertEqual(end, "needs-person")
        self.assertIn("could not be checked", reason)

    def test_needs_person_passes_its_reason(self):
        self.assertEqual(self.verify({"end": "needs-person", "reason": "a choice"}), ("needs-person", "a choice", None))
        self.assertEqual(self.gh_server.requests, [])

    def test_a_record_that_is_not_valid(self):
        self.assertEqual(self.verify({"end": "merged", "pull_request": "12"})[0], "needs-person")
        path = finish.record_path(self.root, REPO, 7)
        path.parent.mkdir(parents=True)
        path.write_text("{", encoding="utf-8")
        self.assertEqual(finish.read_record(self.root, REPO, 7)["end"], "needs-person")
        path.write_text(json.dumps({"repo": REPO, "issue": 8, "end": "merged", "pull_request": 12}), encoding="utf-8")
        self.assertIn("not valid", finish.read_record(self.root, REPO, 7)["reason"])
        self.assertIsNone(finish.read_record(self.root, REPO, 9))
