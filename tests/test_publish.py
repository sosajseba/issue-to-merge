"""itm comment, itm review and itm issue against a fake GitHub: each control
refuses before anything is written, a dry run writes nothing, and what was
published is read back."""
from .fakegithub import BASE, FAKE_SECRET, HEAD, OWNER, GitHubCase


class CommentTest(GitHubCase):
    def setUp(self):
        super().setUp()
        self.routes[("GET", BASE + "/issues/7")] = (200, {"number": 7, "title": "A bug", "pull_request": {}})
        self.posted = []

        def post(request):
            self.posted.append(request.json())
            return 201, {"id": 99, "html_url": "https://github.example.invalid/c/99"}

        self.routes[("POST", BASE + "/issues/7/comments")] = post
        self.routes[("GET", BASE + "/issues/comments/99")] = lambda r: (200, {"body": self.posted[-1]["body"]})

    def test_publishes_and_reads_it_back(self):
        code, out, err = self.itm("comment", "demo", "7", "--body-file", self.body_file("Looks good.\r\n\n"))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.posted, [{"body": "Looks good."}])
        self.assertIn("(pull request): A bug", out)
        self.assertIn("published body identical to the file", out)

    def test_the_body_can_come_from_stdin(self):
        code, out, err = self.itm("comment", "demo", "7", "--body-file", "-", stdin="From stdin\n".encode("utf-8"))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.posted, [{"body": "From stdin"}])

    def test_a_dry_run_publishes_nothing(self):
        code, out, err = self.itm("comment", "demo", "7", "--body-file", self.body_file("ok"), "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("dry run", out)
        self.assertNoWrites()

    def test_an_empty_body_is_refused(self):
        code, _, err = self.itm("comment", "demo", "7", "--body-file", self.body_file("  \n\n"))
        self.assertEqual(code, 1)
        self.assertIn("empty", err)
        self.assertNoWrites()

    def test_a_credential_in_the_body_is_refused_without_showing_it(self):
        code, out, err = self.itm("comment", "demo", "7", "--body-file", self.body_file("token %s\n" % FAKE_SECRET))
        self.assertEqual(code, 1)
        self.assertIn("does not pass the policy", err)
        self.assertNotIn(FAKE_SECRET, out + err)
        self.assertNoWrites()

    def test_a_published_body_that_differs_is_an_error(self):
        self.routes[("GET", BASE + "/issues/comments/99")] = (200, {"body": "something else"})
        code, _, err = self.itm("comment", "demo", "7", "--body-file", self.body_file("mine"))
        self.assertEqual(code, 1)
        self.assertIn("differs from the file", err)

    def test_invalid_repo_and_number_are_refused_before_the_network(self):
        for args, fragment in ((("other/demo", "7"), "Invalid repo name"), (("demo", "7a"), "numeric"),
                               (("..", "7"), "Invalid repo name")):
            code, _, err = self.itm("comment", *args, "--body-file", self.body_file("ok"))
            self.assertEqual(code, 1)
            self.assertIn(fragment, err)
        self.assertEqual(self.gh_server.requests, [])

    def test_without_the_github_account_it_stops(self):
        (self.root / ".itm" / "config.env").write_text("ITM_GIT_EMAIL=dev@example.invalid\n", encoding="utf-8")
        code, _, err = self.itm("comment", "demo", "7", "--body-file", self.body_file("ok"))
        self.assertEqual(code, 1)
        self.assertIn("ITM_GITHUB_OWNER", err)
        self.assertEqual(self.gh_server.requests, [])


class ReviewTest(GitHubCase):
    def setUp(self):
        super().setUp()
        self.pr = {"state": "open", "title": "Add a thing", "head": {"sha": HEAD}, "user": {"login": "someone"}}
        self.routes[("GET", BASE + "/pulls/3")] = lambda r: (200, self.pr)
        self.posted = []

        def post(request):
            self.posted.append(request.json())
            return 200, {"id": 5, "state": "COMMENTED", "html_url": "https://github.example.invalid/r/5"}

        self.routes[("POST", BASE + "/pulls/3/reviews")] = post
        self.routes[("GET", BASE + "/pulls/3/reviews/5")] = lambda r: (
            200, {"body": self.posted[-1]["body"], "commit_id": HEAD})

    def review(self, *extra, body="Two notes.\n", commit=HEAD[:8]):
        return self.itm("review", "demo", "3", "--event", "COMMENT", "--commit", commit,
                        "--body-file", self.body_file(body), *extra)

    def test_publishes_anchored_to_the_reviewed_head(self):
        code, out, err = self.review()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.posted, [{"event": "COMMENT", "commit_id": HEAD, "body": "Two notes."}])
        self.assertIn("published body identical", out)

    def test_a_head_that_moved_is_refused(self):
        code, _, err = self.review(commit="c" * 40)
        self.assertEqual(code, 1)
        self.assertIn("changed since the review", err)
        self.assertNoWrites()

    def test_a_closed_pull_request_is_refused(self):
        self.pr["state"] = "closed"
        code, _, err = self.review()
        self.assertEqual(code, 1)
        self.assertIn("is not open", err)
        self.assertNoWrites()

    def test_the_policy_applies_to_the_body(self):
        code, _, err = self.review(body='password = "%s"\n' % ("s3cr3t-value-" * 3))
        self.assertEqual(code, 1)
        self.assertIn("does not pass the policy", err)
        self.assertNoWrites()

    def test_an_empty_body_is_refused(self):
        code, _, err = self.review(body="\n")
        self.assertEqual(code, 1)
        self.assertIn("empty", err)
        self.assertNoWrites()

    def test_a_dry_run_publishes_nothing(self):
        code, out, err = self.review("--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("dry run", out)
        self.assertNoWrites()

    def test_the_commit_has_to_be_a_sha(self):
        code, _, err = self.review(commit="main")
        self.assertEqual(code, 1)
        self.assertIn("--commit", err)
        self.assertEqual(self.gh_server.requests, [])

    def test_a_published_body_that_differs_is_an_error(self):
        self.routes[("GET", BASE + "/pulls/3/reviews/5")] = (200, {"body": "edited", "commit_id": HEAD})
        code, _, err = self.review()
        self.assertEqual(code, 1)
        self.assertIn("differs from the file", err)

    def test_a_review_published_on_another_commit_is_an_error(self):
        self.routes[("GET", BASE + "/pulls/3/reviews/5")] = lambda r: (
            200, {"body": self.posted[-1]["body"], "commit_id": "d" * 40})
        code, _, err = self.review()
        self.assertEqual(code, 1)
        self.assertIn("not on the reviewed head", err)


class IssueTest(GitHubCase):
    def setUp(self):
        super().setUp()
        self.routes[("GET", BASE + "/labels")] = (200, [{"name": "bug"}, {"name": "docs"}])
        self.open_issues = [{"number": 1, "title": "Old one", "html_url": "u1"},
                            {"number": 2, "title": "Same title", "pull_request": {}, "html_url": "u2"}]
        self.routes[("GET", BASE + "/issues")] = lambda r: (200, self.open_issues)
        self.created = []

        def post(request):
            self.created.append(request.json())
            return 201, {"number": 10, "html_url": "https://github.example.invalid/i/10"}

        self.routes[("POST", BASE + "/issues")] = post
        self.routes[("GET", BASE + "/issues/10")] = lambda r: (200, dict(
            self.created[-1], labels=[{"name": n} for n in self.created[-1]["labels"]]))

    def issue(self, *extra, title="Same title", body="What and why.\n"):
        return self.itm("issue", "demo", "--title", title, "--body-file", self.body_file(body), *extra)

    def test_creates_it_and_reads_it_back(self):
        code, out, err = self.issue("--label", "bug", "--label", "bug", "--label", "docs")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.created, [{"title": "Same title", "body": "What and why.", "labels": ["bug", "docs"]}])
        self.assertIn("identical to what was asked", out)

    def test_a_pull_request_with_the_same_title_is_not_a_duplicate(self):
        code, _, err = self.issue()
        self.assertEqual(code, 0, err)

    def test_an_open_issue_with_the_same_title_is_refused(self):
        code, _, err = self.issue(title="Old one")
        self.assertEqual(code, 1)
        self.assertIn("already an open issue", err)
        self.assertNoWrites()

    def test_a_label_that_does_not_exist_is_refused(self):
        code, _, err = self.issue("--label", "priority-high")
        self.assertEqual(code, 1)
        self.assertIn("priority-high", err)
        self.assertNoWrites()

    def test_the_policy_applies_to_the_title(self):
        code, out, err = self.issue(title="Leak %s" % FAKE_SECRET)
        self.assertEqual(code, 1)
        self.assertIn("does not pass the policy", err)
        self.assertNotIn(FAKE_SECRET, out + err)
        self.assertNoWrites()

    def test_a_local_path_of_the_work_folder_is_refused(self):
        code, _, err = self.issue(body="See %s/repos/demo\n" % self.root.as_posix())
        self.assertEqual(code, 1)
        self.assertIn("local path", err)
        self.assertNoWrites()

    def test_an_empty_title_or_body_is_refused(self):
        for kwargs in ({"title": "  "}, {"body": "\n"}):
            code, _, err = self.issue(**kwargs)
            self.assertEqual(code, 1)
            self.assertIn("empty", err)
        self.assertNoWrites()

    def test_a_dry_run_creates_nothing(self):
        code, out, err = self.issue("--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("dry run", out)
        self.assertNoWrites()

    def test_labels_that_differ_after_creating_are_an_error(self):
        self.routes[("GET", BASE + "/issues/10")] = lambda r: (200, dict(self.created[-1], labels=[]))
        code, _, err = self.issue("--label", "bug")
        self.assertEqual(code, 1)
        self.assertIn("labels differ", err)

    def test_it_goes_to_the_account_of_the_work_folder(self):
        self.issue()
        self.assertTrue(all(r.path.startswith("/repos/%s/demo" % OWNER) for r in self.gh_server.requests))
