"""The mark of an autopilot session (ITM_AUTOPILOT_SESSION): one test per
refusal, each of which fails without its check."""
import io
import json
import os
import unittest
from unittest import mock
from urllib.parse import urlencode

from issue_to_merge import session

from .fakegithub import BASE, GitHubCase
from issue_to_merge.github import GitHub

from .gitfixtures import needs_git
from .helpers import write
from .test_circuit import CircuitCase
from .test_github import FakeServer

REFUSED = "This autopilot session is of other@7"


def marked(case, mark):
    """Run the rest of the test inside a session with that mark."""
    patcher = mock.patch.dict(os.environ, {session.MARKER: mark})
    patcher.start()
    case.addCleanup(patcher.stop)


@needs_git
class CircuitSessionTest(CircuitCase):
    def refs(self):
        return self.git("-C", self.remote, "for-each-ref", "--format=%(refname) %(objectname)").stdout

    def on_a_work_branch(self):
        """A work branch with one commit and something staged, made before the
        session starts."""
        self.work_branch()
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "a", "feat: a"))
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        self.git("-C", self.repo, "add", "b.txt")

    def test_branch_on_another_repo(self):
        marked(self, "other@7")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"),
                         REFUSED, "itm branch does not run on demo")
        self.assertEqual(self.branch(self.repo), "main")

    def test_commit_on_another_repo(self):
        self.on_a_work_branch()
        before = self.head(self.repo)
        marked(self, "other@7")
        self.assertFails(self.itm("commit", "demo", "-m", "feat: b"), REFUSED, "itm commit does not run on demo")
        self.assertEqual(self.head(self.repo), before)

    def test_sync_main_on_another_repo(self):
        self.work_branch()
        self.advance_main()
        before = self.head(self.repo)
        marked(self, "other@7")
        self.assertFails(self.itm("sync-main", "demo"), REFUSED, "itm sync-main does not run on demo")
        self.assertEqual(self.head(self.repo), before)

    def test_push_on_another_repo(self):
        self.on_a_work_branch()
        before = self.refs()
        marked(self, "other@7")
        for extra in ([], ["--dry-run"]):
            self.assertFails(self.itm("push", "demo", *extra), REFUSED, "itm push does not run on demo")
        self.assertEqual(self.refs(), before)

    def test_the_session_works_on_its_own_repo_and_worktree(self):
        marked(self, "demo@12")
        self.assertOk(self.itm("branch", "demo", "--branch", "fix/12-x", "--task", "t", "--worktree", "--offline"))
        copy = self.root / "repos" / ".wt" / "demo-12"
        (copy / "a.txt").write_text("a\n", encoding="utf-8")
        self.assertOk(self.itm("commit", "demo@12", "--stage-all", "-m", "feat: a"))
        self.assertOk(self.itm("sync-main", "demo@12"))
        self.assertOk(self.itm("push", "demo@12"))
        self.assertIn("refs/heads/fix/12-x", self.refs())

    def test_a_mark_that_is_not_repo_at_n_owns_no_repo(self):
        for mark in ("demo", "demo@x", " "):
            with mock.patch.dict(os.environ, {session.MARKER: mark}):
                self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"),
                                 "which is not <repo>@<n>")
        self.assertEqual(self.branch(self.repo), "main")


@needs_git
class AttributionTest(CircuitCase):
    """A session signs its commits and pull requests (Autopilot-Session); a
    manual session does not."""

    def message(self):
        return self.git("-C", self.repo, "log", "-1", "--format=%B").stdout.strip()

    def author(self, ref="HEAD"):
        return self.git("-C", self.repo, "log", "-1", "--format=%an <%ae>", ref).stdout.strip()

    def test_a_commit_of_a_session_carries_the_trailer_with_the_same_identity(self):
        self.work_branch()
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "a", "feat: a"))
        marked(self, "demo@5")
        write(self.repo / "b.txt", "b\n")
        self.assertOk(self.itm("commit", "demo", "--stage-all", "-m", "feat: b", "-m", "The body."))
        self.assertEqual(self.message(), "feat: b\n\nThe body.\n\nAutopilot-Session: demo@5")
        self.assertEqual(self.author(), self.author("HEAD~1"))

    def test_with_a_file_or_the_standard_input_too(self):
        self.work_branch()
        marked(self, "demo@5")
        write(self.repo / "a.txt", "a\n")
        write(self.root / "message.txt", "feat: a\n")
        self.assertOk(self.itm("commit", "demo", "--stage-all", "-F", str(self.root / "message.txt")))
        trailers = "--format=%(trailers:key=Autopilot-Session,valueonly)"
        self.assertEqual(self.git("-C", self.repo, "log", "-1", trailers).stdout.strip(), "demo@5")
        stdin = mock.Mock()
        stdin.buffer = io.BytesIO(b"feat: b\n")
        write(self.repo / "b.txt", "b\n")
        self.assertOk(self.itm("commit", "demo", "--stage-all", "-F", "-", stdin=stdin))
        self.assertEqual(self.git("-C", self.repo, "log", "-1", trailers).stdout.strip(), "demo@5")

    def test_a_manual_session_adds_nothing(self):
        self.work_branch()
        write(self.repo / "a.txt", "a\n")
        self.assertOk(self.itm("commit", "demo", "--stage-all", "-m", "feat: a"))
        self.assertEqual(self.message(), "feat: a")
        self.assertEqual(session.trailer(), "")
        self.assertEqual(session.mark_body("Closes #3"), "Closes #3")

    def committed_branch(self):
        self.work_branch()
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "a", "feat: a"))
        self.git("-C", self.repo, "remote", "set-url", "origin", "https://github.com/octo-org/demo.git")
        self.git("-C", self.repo, "remote", "set-url", "--push", "origin", self.remote)

    def test_the_dry_run_says_it_only_in_a_session(self):
        self.committed_branch()
        args = ("push", "demo", "--pr", "--title", "Add a", "--body", "Closes #3", "--dry-run")
        self.assertNotIn("attribution", self.assertOk(self.itm(*args)))
        marked(self, "demo@3")
        self.assertIn("attribution: the body carries at its foot the autopilot session demo@3",
                      self.assertOk(self.itm(*args)))

    def test_the_pull_request_of_a_session_carries_the_footer(self):
        self.committed_branch()
        api = FakeServer()
        self.addCleanup(api.close)
        # No pull request open yet for the branch: the push opens it.
        api.routes["/repos/octo-org/demo/pulls?" + urlencode(
            {"head": "octo-org:feature/change", "base": "main", "state": "open"})] = (
            200, {"Content-Type": "application/json"}, b"[]")
        api.routes["/repos/octo-org/demo/pulls"] = (
            201, {"Content-Type": "application/json"},
            json.dumps({"number": 5, "html_url": "https://github.com/octo-org/demo/pull/5"}).encode())
        marked(self, "demo@3")
        with mock.patch("issue_to_merge.github.client", return_value=GitHub("dummy-token", api=api.url(""))):
            self.assertOk(self.itm("push", "demo", "--pr", "--title", "Add a", "--body", "Adds a.\n\nCloses #3\n"))
        sent = [json.loads(body)["body"] for method, _, _, body in api.requests if method == "POST"]
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0].startswith("Adds a.\n\nCloses #3\n\n---\nOpened by the autopilot session `demo@3`"),
                        sent[0])
        self.assertTrue(sent[0].endswith("\n\nAutopilot-Session: demo@3\n"), sent[0])


class MergeSessionTest(GitHubCase):
    def test_merge_on_another_repo(self):
        marked(self, "other@7")
        for extra in ([], ["--dry-run"]):
            code, _, err = self.itm("merge", "demo", "5", *extra)
            self.assertEqual(code, 1)
            self.assertIn("itm merge does not run on demo", err)
        self.assertEqual(self.gh_server.requests, [])


class IssueSessionTest(GitHubCase):
    def setUp(self):
        super().setUp()
        self.created = []
        self.routes[("GET", BASE + "/labels")] = (200, [{"name": n} for n in ("bug", "manual", "revert")])
        self.routes[("GET", BASE + "/issues")] = (200, [])

        def post(request):
            self.created.append(request.json())
            return 201, {"number": 10, "html_url": "u10"}

        self.routes[("POST", BASE + "/issues")] = post
        self.routes[("GET", BASE + "/issues/10")] = lambda r: (200, dict(
            self.created[-1], labels=[{"name": n} for n in self.created[-1]["labels"]]))

    def issue(self, *extra):
        return self.itm("issue", "demo", "--title", "A title", "--body-file", self.body_file("What and why.\n"),
                        *extra)

    def test_a_session_always_adds_manual(self):
        # Of its own repo or of another one.
        for mark in ("demo@7", "other@7"):
            with mock.patch.dict(os.environ, {session.MARKER: mark}):
                for labels, expected in (([], ["manual"]), (["--label", "bug"], ["bug", "manual"]),
                                         (["--label", "manual", "--label", "bug"], ["manual", "bug"])):
                    code, out, err = self.issue(*labels)
                    self.assertEqual(code, 0, out + err)
                    self.assertEqual(self.created[-1]["labels"], expected)

    def test_outside_a_session_manual_is_not_added(self):
        code, out, err = self.issue("--label", "bug")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.created[-1]["labels"], ["bug"])

    def test_revert_is_never_added(self):
        for mark in ("", "demo@7"):
            with mock.patch.dict(os.environ, {session.MARKER: mark}):
                for name in ("revert", "Revert"):
                    code, _, err = self.issue("--label", name)
                    self.assertEqual(code, 1)
                    self.assertIn("does not add the revert label", err)
        self.assertNoWrites()


class IssueCriteriaTest(GitHubCase):
    """In a repo where the autopilot is on, an issue it would take needs
    acceptance criteria. Each test fails without its check."""
    GOOD = "Why.\n\n## Acceptance criteria\n- It works.\n"

    def setUp(self):
        super().setUp()
        self.created = []
        self.routes[("GET", BASE + "/issues")] = (200, [])

        def post(request):
            self.created.append(request.json())
            return 201, {"number": 10, "html_url": "u10"}

        self.routes[("POST", BASE + "/issues")] = post
        self.routes[("GET", BASE + "/issues/10")] = lambda r: (200, dict(
            self.created[-1], labels=[{"name": n} for n in self.created[-1]["labels"]]))
        self.routes[("GET", "/user")] = (200, {"login": "approver"})
        self.routes[("GET", BASE + "/labels")] = (200, [{"name": n} for n in ("bug", "manual", "on-hold", "tracked")])

    def catalog(self, options=""):
        path = self.root / "catalog"
        path.mkdir(exist_ok=True)
        (path / "autopilot.tsv").write_text("demo\tapprover,other\tpr\t1\t%s\n" % options, encoding="utf-8")

    def issue(self, body, *extra):
        return self.itm("issue", "demo", "--title", "A title", "--body-file", self.body_file(body), *extra)

    def test_without_criteria_it_stops(self):
        self.catalog()
        for body in ("What and why.\n", "## Acceptance criteria\n\n## Other\nx\n", "## Acceptance criteria\n   \n"):
            code, _, err = self.issue(body)
            self.assertEqual(code, 1, body)
            self.assertIn("## Acceptance criteria", err)
        self.assertNoWrites()

    def test_the_criteria_heading_of_the_row(self):
        self.catalog("criteria=Criterios de aceptacion")
        own = "Por que.\n\n## Criterios de aceptacion\n- Anda.\n"
        code, out, err = self.issue(own)
        self.assertEqual(code, 0, out + err)
        code, out, err = self.issue(self.GOOD)
        self.assertEqual(code, 0, out + err)
        writes = len(self.created)
        for body in ("Por que.\n\n## Criterios de aceptacion\n\n## Otro\nx\n", "Sin criterios.\n"):
            code, _, err = self.issue(body)
            self.assertEqual(code, 1, body)
            self.assertIn("## Criterios de aceptacion", err)
        self.assertEqual(len(self.created), writes)

    def test_a_zone_that_is_whole_reserved_warns(self):
        self.catalog()
        zone = self.GOOD + "\n## Zone\n- `infra/main.tf`\n"
        code, out, err = self.issue(zone)
        self.assertEqual(code, 0, err)
        self.assertIn("the whole zone of the issue is reserved for the person", err)
        self.assertIn("/itm go-ahead", err)
        self.assertNotIn("the autopilot will take this issue", out)
        self.assertEqual(len(self.created), 1)
        for args, body in (((), zone + "- `src/app`\n"), (("--label", "manual"), zone)):
            code, out, err = self.issue(body, *args)
            self.assertEqual(code, 0, err)
            self.assertNotIn("reserved", err)

    def test_with_criteria_it_is_created_and_says_the_autopilot_takes_it(self):
        self.catalog()
        code, out, err = self.issue(self.GOOD)
        self.assertEqual(code, 0, out + err)
        self.assertIn("the autopilot will take this issue", out)

    def test_manual_or_a_label_that_keeps_it_out_needs_no_criteria(self):
        self.catalog()
        for label in ("manual", "on-hold"):
            code, out, err = self.issue("No criteria.\n", "--label", label)
            self.assertEqual(code, 0, out + err)
            self.assertNotIn("the autopilot will take", out)

    def test_the_label_names_are_the_ones_of_the_repo(self):
        self.catalog("label-manual=tracked")
        code, _, _ = self.issue("No criteria.\n", "--label", "manual")
        self.assertEqual(code, 1)
        code, out, err = self.issue("No criteria.\n", "--label", "tracked")
        self.assertEqual(code, 0, out + err)

    def test_someone_who_does_not_approve_is_not_checked(self):
        self.catalog()
        self.routes[("GET", "/user")] = (200, {"login": "stranger"})
        code, out, err = self.issue("No criteria.\n")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("the autopilot will take", out)

    def test_only_the_author_counts_not_a_label(self):
        self.catalog()
        self.routes[("GET", BASE + "/labels")] = (200, [{"name": "autopilot"}])
        self.routes[("GET", "/user")] = (200, {"login": "stranger"})
        code, out, err = self.issue("No criteria.\n", "--label", "autopilot")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("the autopilot will take", out)
        self.routes[("GET", "/user")] = (200, {"login": "approver"})
        self.assertEqual(self.issue("No criteria.\n", "--label", "autopilot")[0], 1)

    def test_a_repo_outside_the_catalog_is_not_checked(self):
        self.catalog()
        (self.root / "catalog" / "autopilot.tsv").write_text("other\tapprover\n", encoding="utf-8")
        code, out, err = self.issue("No criteria.\n")
        self.assertEqual(code, 0, out + err)

    def test_a_session_issue_is_manual_so_it_needs_no_criteria(self):
        self.catalog()
        marked(self, "demo@7")
        code, out, err = self.issue("No criteria.\n")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.created[-1]["labels"], ["manual"])

    def test_the_revert_label_of_the_repo_is_refused(self):
        self.catalog("label-revert=undo")
        code, _, err = self.issue(self.GOOD, "--label", "undo")
        self.assertEqual(code, 1)
        self.assertIn("does not add the undo label", err)

    def test_the_autopilot_state_labels_are_refused(self):
        # in-progress and needs-person are the autopilot's own state: by the
        # defaults and by the names of the row, in any case and with spaces,
        # with or without --dry-run, before creating anything.
        for options, names in (("", ("in-progress", "Needs-Person", " needs-person ", "IN-PROGRESS")),
                               ("label-in-progress=working\tlabel-needs-person=stuck",
                                ("working", " Stuck ", "in-progress", "Needs-Person"))):
            self.catalog(options)
            for name in names:
                for extra in ((), ("--dry-run",)):
                    code, _, err = self.issue(self.GOOD, "--label", name, *extra)
                    self.assertEqual(code, 1, (options, name, extra))
                    own = {"in-progress": "working", "needs-person": "stuck"} if options else {}
                    shown = own.get(name.strip().lower(), name.strip().lower())
                    self.assertIn("itm issue does not add the %s label" % shown, err.lower())
                    self.assertIn("autopilot", err)
        self.assertEqual(self.created, [])

    def test_the_other_labels_still_pass(self):
        self.catalog("label-in-progress=working\tlabel-needs-person=stuck")
        for label in ("manual", "on-hold", "bug", "tracked"):
            code, out, err = self.issue(self.GOOD, "--label", label)
            self.assertEqual(code, 0, (label, out + err))


class ApiSessionTest(GitHubCase):
    def refused(self, fragment, *args):
        code, out, err = self.itm("api", *args)
        self.assertEqual(code, 1, "%s: %s%s" % (args, out, err))
        self.assertIn(fragment, err, args)
        self.assertNoWrites()

    def test_a_session_does_not_create_issues(self):
        marked(self, "demo@7")
        for path in ("repos/octo-org/demo/issues", "repos/octo-org/demo/issues/",
                     "repos/octo-org/demo/import/issues", "repos/octo-org/other/ISSUES"):
            self.refused("created with itm issue", path, "-X", "POST", "-f", "title=t")

    def test_a_session_does_not_reopen_an_issue_or_a_pull_request(self):
        marked(self, "demo@7")
        for path in ("repos/octo-org/demo/issues/3", "repos/octo-org/demo/pulls/3"):
            for value in ("open", "OPEN"):
                self.refused("does not reopen", path, "-X", "PATCH", "-f", "state=" + value)

    def test_a_session_does_not_touch_labels(self):
        marked(self, "demo@7")
        for method, path, extra in (
                ("POST", "repos/octo-org/demo/labels", ["-f", "name=x"]),
                ("PATCH", "repos/octo-org/demo/labels/manual", ["-f", "new_name=x"]),
                ("DELETE", "repos/octo-org/demo/labels/manual", []),
                ("POST", "repos/octo-org/demo/issues/3/labels", ["-f", "labels[]=bug"]),
                ("PUT", "repos/octo-org/demo/issues/3/labels", ["-f", "labels[]"]),
                ("DELETE", "repos/octo-org/demo/issues/3/labels/manual", []),
                ("PATCH", "repos/octo-org/demo/issues/3", ["-f", "labels[]"]),
                ("PATCH", "repos/octo-org/demo/pulls/3", ["-f", "labels[]=bug"])):
            self.refused("does not touch labels", path, "-X", method, *extra)

    def test_a_session_writes_only_to_a_path_without_query_or_fragment(self):
        marked(self, "demo@7")
        for path in ("repos/octo-org/demo/issues/3?state=open", "repos/octo-org/demo/issues/3#x"):
            self.refused("without ? or #", path, "-X", "PATCH", "-f", "title=t")

    def test_other_writes_and_reads_of_a_session_go_on(self):
        marked(self, "demo@7")
        self.routes[("PATCH", BASE + "/issues/3")] = (200, {})
        self.routes[("GET", BASE + "/labels")] = (200, [])
        for args in (("repos/octo-org/demo/issues/3", "-X", "PATCH", "-f", "state=closed"),
                     ("repos/octo-org/demo/labels",)):
            code, out, err = self.itm("api", *args)
            self.assertEqual(code, 0, out + err)

    def test_the_revert_label_of_the_repo_is_not_added_either(self):
        (self.root / "catalog").mkdir()
        (self.root / "catalog" / "autopilot.tsv").write_text("demo\tapprover\tpr\t1\tlabel-revert=undo\n",
                                                             encoding="utf-8")
        self.refused("does not add the revert label", "repos/octo-org/demo/issues/3/labels", "-X", "POST",
                     "-f", "labels[]=undo")

    def test_no_write_adds_revert_even_outside_a_session(self):
        for method, path, extra in (
                ("POST", "repos/octo-org/demo/issues/3/labels", ["-f", "labels[]=revert"]),
                ("PUT", "repos/octo-org/demo/issues/3/labels", ["-f", "labels[]=bug", "-f", "labels[]=Revert"]),
                ("POST", "repos/octo-org/demo/issues/3/labels", ["-f", "labels=revert"]),
                ("PATCH", "repos/octo-org/demo/issues/3", ["-f", "labels[]=revert"]),
                ("PATCH", "repos/octo-org/demo/pulls/3", ["-f", "labels[]=revert"]),
                ("POST", "repos/octo-org/demo/issues", ["-f", "title=t", "-f", "labels[]=revert"]),
                ("PATCH", "repos/octo-org/demo/labels/bug", ["-f", "new_name=revert"]),
                ("PATCH", "repos/octo-org/demo/labels/bug", ["-f", "name=revert"])):
            self.refused("does not add the revert label", path, "-X", method, *extra)

    def test_outside_a_session_labels_are_written_as_before(self):
        self.routes[("POST", BASE + "/labels")] = (201, {"name": "revert"})
        self.routes[("POST", BASE + "/issues/3/labels")] = (200, [])
        for args in (("repos/octo-org/demo/labels", "-X", "POST", "-f", "name=revert"),
                     ("repos/octo-org/demo/issues/3/labels", "-X", "POST", "-f", "labels[]=bug")):
            code, out, err = self.itm("api", *args)
            self.assertEqual(code, 0, out + err)


if __name__ == "__main__":
    unittest.main()
