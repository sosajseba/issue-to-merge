"""itm ci: the runs of a pull request or a commit, the log quoted with
credentials hidden, the rerun of failed jobs, the waits with their exit codes
(against a fake clock and scripted answers) and the argument errors that exit
with 2."""
import subprocess
import unittest

from issue_to_merge.commands import ci
from issue_to_merge.github import GitHubError

from .fakegithub import BASE, FAKE_SECRET, HEAD, MAIN_SHA, OWNER, GitHubCase
from .gitfixtures import GitCase, needs_git


def run(id_, name, status, conclusion=None, attempt=1, event="pull_request", workflow=None):
    return {"id": id_, "name": name, "status": status, "conclusion": conclusion, "run_attempt": attempt,
            "run_number": id_, "event": event, "workflow_id": workflow or name}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Scripted:
    """A client whose answers come from lists, one per call: a value, or an
    exception to raise. The last one repeats."""

    def __init__(self, prs, runs):
        self.prs, self.runs = list(prs), list(runs)
        self.calls = []

    @staticmethod
    def _next(items):
        item = items.pop(0) if len(items) > 1 else items[0]
        if isinstance(item, Exception):
            raise item
        return item

    def get(self, path, params=None, accept=None):
        self.calls.append(("get", path))
        return self._next(self.prs)

    def paginate(self, path, params=None, key=None):
        self.calls.append(("paginate", path, (params or {}).get("head_sha")))
        return self._next(self.runs)


def pr(sha=HEAD, **extra):
    data = {"head": {"sha": sha, "ref": "fix/1-x"}, "base": {"ref": "main"}, "state": "open", "title": "T"}
    data.update(extra)
    return data


class LogLinesTest(unittest.TestCase):
    def test_up_to_the_first_error_without_timestamps_and_hiding_credentials(self):
        text = ("2026-01-01T00:00:00.1234567Z setup\r\n"
                "2026-01-01T00:00:01Z export TOKEN=%s\n"
                "2026-01-01T00:00:02Z running\n"
                "2026-01-01T00:00:03Z ##[error]Process completed with exit code 1.\n"
                "2026-01-01T00:00:04Z cleanup\n" % FAKE_SECRET)
        self.assertEqual(ci.log_lines(text, 40), ["setup", ci.HIDDEN, "running",
                                                   "##[error]Process completed with exit code 1."])
        self.assertEqual(ci.log_lines(text, 2), ["running", "##[error]Process completed with exit code 1."])

    def test_the_error_of_the_failed_step_and_not_a_notice_of_one_before(self):
        # setup-python left a pip notice as an error in a step that passed,
        # and the log ended there: the failing test was never shown.
        text = ("2026-01-01T00:00:01.1Z setup\n"
                "2026-01-01T00:00:02.1Z ##[error]a new release of pip is available\n"
                "2026-01-01T00:00:02.9Z FAIL: test_x\n"
                "2026-01-01T00:00:03.1Z export TOKEN=%s\n"
                "2026-01-01T00:00:04.9Z ##[error]Process completed with exit code 1.\n"
                "2026-01-01T00:00:07.1Z ##[error]cleanup\n" % FAKE_SECRET)
        # The step started in the second of the notice.
        job = {"steps": [{"name": "setup", "conclusion": "success"},
                         {"name": "tests", "conclusion": "failure", "started_at": "2026-01-01T00:00:02Z",
                          "completed_at": "2026-01-01T00:00:04Z"}]}
        self.assertEqual(ci.log_lines(text, 3, ci.failed_step(job)),
                         ["FAIL: test_x", ci.HIDDEN, "##[error]Process completed with exit code 1."])
        # Without its times, or with no error in them, as without a step.
        for step in (None, {"conclusion": "failure"},
                     {"started_at": "2026-01-01T00:00:05Z", "completed_at": "2026-01-01T00:00:06Z"}):
            self.assertEqual(ci.log_lines(text, 1, step), ["##[error]a new release of pip is available"])

    def test_a_printed_key_is_hidden_whole_and_unquoted_assignments_too(self):
        # Built in parts: the versioned text never holds a whole key header.
        kind = "OPENSSH " + "PRIVATE" + " KEY"
        text = ("start\n-----BEGIN %s-----\nb3BlbnNzaC1rZXktdjEAAAAA\nQUJDREVGR0hJSktMTU5P\n"
                "-----END %s-----\nDB_PASSWORD=Zq8vLm3Np7Rt\nexport API_KEY=short\n"
                "client_secret: abc\nend\n" % (kind, kind))
        self.assertEqual(ci.log_lines(text, 40), ["start"] + [ci.HIDDEN] * 7 + ["end"])

    def test_without_an_error_the_end_of_the_log(self):
        self.assertEqual(ci.log_lines("a\nb\nc\n\n\n", 2), ["b", "c"])


class WaitTest(unittest.TestCase):
    def wait(self, gh, **kwargs):
        clock, lines = Clock(), []
        kwargs.setdefault("limit", 600)
        result = ci.wait(gh, OWNER, "demo", "1", sleep=clock.sleep, clock=clock, out=lines.append, **kwargs)
        return result, lines, clock

    def test_green_red_and_reruns(self):
        gh = Scripted([pr()], [[run(1, "test", "in_progress")], [run(1, "test", "completed", "success"),
                                                                  run(2, "lint", "completed", "skipped")]])
        self.assertEqual(self.wait(gh)[0], "green")
        gh = Scripted([pr()], [[run(1, "test", "completed", "failure")]])
        self.assertEqual(self.wait(gh)[0], "red")
        # A rerun that passed replaces the attempt that failed.
        gh = Scripted([pr()], [[run(1, "test", "completed", "failure"), run(1, "test", "completed", "success", 2)]])
        self.assertEqual(self.wait(gh)[0], "green")

    def test_the_push_run_of_a_workflow_does_not_hide_its_red_pull_request_run(self):
        gh = Scripted([pr()], [[run(1, "test", "completed", "failure", workflow=7),
                                run(2, "test", "completed", "success", event="push", workflow=7)]])
        self.assertEqual(self.wait(gh)[0], "red")

    def test_the_limit_counts_while_waiting_for_the_expected_head(self):
        gh = Scripted([pr("e" * 40)], [[]])
        result, _, clock = self.wait(gh, expected=HEAD, limit=60)
        self.assertEqual(result, "limit")
        self.assertLess(clock.now, ci.GRACE)

    def test_no_runs_is_final_only_after_the_grace(self):
        gh = Scripted([pr(mergeable=False)], [[]])
        result, lines, clock = self.wait(gh)
        self.assertEqual(result, "no runs")
        self.assertGreaterEqual(clock.now, ci.GRACE)
        self.assertTrue(any("itm sync-main demo" in line for line in lines))

    def test_runs_that_arrive_late_are_awaited(self):
        gh = Scripted([pr()], [[], [], [run(1, "test", "completed", "success")]])
        self.assertEqual(self.wait(gh)[0], "green")

    def test_the_limit_is_not_a_result(self):
        gh = Scripted([pr()], [[run(1, "test", "queued")]])
        result, lines, _ = self.wait(gh, limit=120)
        self.assertEqual(result, "limit")
        self.assertIn("it is not a result", lines[-1])

    def test_it_first_waits_for_the_expected_head(self):
        old = "e" * 40
        gh = Scripted([pr(old), pr(old), pr()], [[run(1, "test", "completed", "success")]])
        result, lines, _ = self.wait(gh, expected=HEAD[:10].upper())
        self.assertEqual(result, "green")
        looked = [c[2] for c in gh.calls if c[0] == "paginate"]
        self.assertTrue(looked)
        self.assertEqual(set(looked), {HEAD}, "the old head's CI was looked at")

    def test_an_expected_head_that_never_comes(self):
        gh = Scripted([pr("e" * 40)], [[run(1, "test", "completed", "success")]])
        result, lines, _ = self.wait(gh, expected=HEAD)
        self.assertEqual(result, "other head")
        self.assertEqual([c for c in gh.calls if c[0] == "paginate"], [])

    def test_a_new_push_is_followed(self):
        new = "f" * 40
        gh = Scripted([pr(), pr(new)], [[run(1, "test", "in_progress")], [run(2, "test", "completed", "failure")]])
        result, lines, _ = self.wait(gh)
        self.assertEqual(result, "red")
        self.assertTrue(any("the head changed to" in line for line in lines))

    def test_network_cuts_are_retried_and_then_no_network(self):
        cut = GitHubError(0, "reset")
        gh = Scripted([cut, GitHubError(502, "bad gateway"), pr()], [[run(1, "test", "completed", "success")]])
        self.assertEqual(self.wait(gh)[0], "green")
        gh = Scripted([pr()], [cut])
        result, lines, _ = self.wait(gh)
        self.assertEqual(result, "no network")
        self.assertEqual(sum("GitHub did not answer" in line for line in lines), ci.CUTS)

    def test_a_404_is_not_retried(self):
        gh = Scripted([GitHubError(404, "Not Found")], [[]])
        with self.assertRaisesRegex(Exception, "could not be read"):
            self.wait(gh)

    def test_wait_commit(self):
        clock = Clock()
        gh = Scripted([None], [[run(1, "deploy", "in_progress", event="push")],
                               [run(1, "deploy", "completed", "success", event="push")]])
        self.assertEqual(ci.wait_commit(gh, OWNER, "demo", MAIN_SHA, sleep=clock.sleep, clock=clock,
                                        out=lambda line: None), "green")
        gh = Scripted([None], [[]])
        self.assertEqual(ci.wait_commit(gh, OWNER, "demo", MAIN_SHA, sleep=clock.sleep, clock=clock,
                                        out=lambda line: None), "no runs")


class WaitMergeTest(unittest.TestCase):
    def wait(self, prs, limit=3600):
        clock = Clock()
        return ci.wait_merge(Scripted(prs, [[]]), OWNER, "demo", "1", limit=limit, sleep=clock.sleep, clock=clock,
                             out=lambda line: None)

    def test_results(self):
        self.assertEqual(self.wait([pr(), pr(merged=True, merged_at="t")]), "merged")
        self.assertEqual(self.wait([pr(), pr(state="closed")]), "closed")
        self.assertEqual(self.wait([pr()], limit=120), "limit")
        self.assertEqual(self.wait([GitHubError(503, "unavailable")]), "no network")

    def test_on_merged_gets_the_merged_pull_request(self):
        clock, seen = Clock(), []
        gh = Scripted([pr(), pr(merged=True, merged_at="t")], [[]])
        ci.wait_merge(gh, OWNER, "demo", "1", sleep=clock.sleep, clock=clock, out=lambda line: None,
                      on_merged=seen.append)
        self.assertEqual([item.get("merged_at") for item in seen], ["t"])
        seen.clear()
        ci.wait_merge(Scripted([pr(state="closed")], [[]]), OWNER, "demo", "1", sleep=clock.sleep, clock=clock,
                      out=lambda line: None, on_merged=seen.append)
        self.assertEqual(seen, [])


class CiCommandTest(GitHubCase):
    def setUp(self):
        super().setUp()
        self.pr = pr()
        self.routes[("GET", BASE + "/pulls/1")] = lambda r: (200, self.pr)
        self.runs = [run(10, "test", "completed", "failure"), run(11, "lint", "completed", "success"),
                     run(12, "deploy", "completed", "failure", event="push")]
        self.routes[("GET", BASE + "/actions/runs")] = lambda r: (
            200, {"total_count": len(self.runs), "workflow_runs": self.runs if r.query.get("head_sha") == [HEAD] else []})
        self.routes[("GET", BASE + "/actions/runs/10/jobs")] = (200, {"jobs": [
            {"id": 100, "name": "unit", "conclusion": "failure",
             "steps": [{"number": 3, "name": "Run tests", "conclusion": "failure",
                        "started_at": "2026-01-01T00:00:01Z", "completed_at": "2026-01-01T00:00:02Z"}]}]})
        self.routes[("GET", BASE + "/actions/runs/11/jobs")] = (200, {"jobs": [
            {"id": 110, "name": "lint", "conclusion": "success"}]})
        self.routes[("GET", BASE + "/actions/runs/12/jobs")] = (200, {"jobs": []})
        self.routes[("GET", BASE + "/actions/jobs/100/logs")] = (
            200, ("2026-01-01T00:00:00Z ok\n2026-01-01T00:00:00Z ##[error]a notice\n2026-01-01T00:00:01Z PAT=%s\n"
                  "2026-01-01T00:00:02Z ##[error]boom\nafter\n" % FAKE_SECRET).encode())
        self.reruns = []
        for id_ in (10, 11, 12):
            self.routes[("POST", BASE + "/actions/runs/%d/rerun-failed-jobs" % id_)] = \
                lambda r, id_=id_: (self.reruns.append(id_) or 201, None)

    def test_wait_merge_records_an_own_merge_by_the_person(self):
        from issue_to_merge import merges
        from .fakegithub import ME
        self.routes[("GET", "/user")] = lambda r: (200, {"login": ME})
        self.pr.update(number=1, state="closed", merged=True, merged_at="2026-01-01T12:00:00Z",
                       created_at="2026-01-01T10:00:00Z", user={"login": "someone-else"})
        code, out, err = self.itm("ci", "demo", "1", "--wait-merge")
        self.assertEqual(code, 0, err)
        self.assertEqual(merges.rows(self.root), [], "another account's pull request is not recorded")
        self.pr["user"] = {"login": ME}
        code, out, err = self.itm("ci", "demo", "1", "--wait-merge")
        self.assertEqual(code, 0, err)
        self.assertIn("recorded in the log of merges as merged by the person", out)
        rows = merges.rows(self.root)
        self.assertEqual([(row["pr"], row["by"], row["hours"]) for row in rows], [(1, "person", 2.0)])
        code, out, err = self.itm("ci", "demo", "1", "--wait-merge")
        self.assertEqual(len(merges.rows(self.root)), 1, "recorded once")
        self.assertNoWrites()

    def test_shows_runs_failed_steps_and_the_quoted_log(self):
        code, out, err = self.itm("ci", "demo", "1", "--log")
        self.assertEqual(code, 0, err)
        self.assertIn("failure  test (run 10, attempt 1)", out)
        self.assertIn("step 3: Run tests (failure)", out)
        self.assertIn("      > ##[error]boom", out)
        self.assertNotIn(FAKE_SECRET, out)
        self.assertNotIn("after", out)

    def test_a_worktree_name_is_the_same_repo(self):
        code, out, err = self.itm("ci", "demo@1", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("of octo-org/demo", out)

    def test_no_runs_and_conflicts(self):
        self.runs = []
        self.pr["mergeable_state"] = "dirty"
        code, out, _ = self.itm("ci", "demo", "1")
        self.assertEqual(code, 0)
        self.assertIn("conflicts with main", out)

    def test_rerun_only_failed_pull_request_runs_on_their_first_attempt(self):
        self.runs.append(run(13, "e2e", "completed", "failure", attempt=2))
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.reruns, [10])
        self.assertIn("was already rerun and failed again", out)

    def test_rerun_also_reruns_a_cancelled_run_of_the_head(self):
        self.runs.append(run(13, "e2e", "completed", "cancelled"))
        self.routes[("POST", BASE + "/actions/runs/13/rerun-failed-jobs")] = \
            lambda r: (self.reruns.append(13) or 201, None)
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(self.reruns), [10, 13])
        self.assertIn("failed or cancelled jobs of e2e (run 13, it was cancelled) were rerun", out)

    def _stuck(self, attempt=2, labels=("macos-latest",), **job):
        """A run past its first attempt whose only job was cancelled."""
        self.runs = [run(13, "test", "completed", "cancelled", attempt=attempt)]
        base = {"id": 130, "name": "macos", "status": "completed", "conclusion": "cancelled", "steps": [],
                "runner_id": 0, "runner_name": "", "labels": list(labels)}
        base.update(job)
        self.routes[("GET", BASE + "/actions/runs/13/jobs")] = (200, {"jobs": [base]})
        self.routes[("POST", BASE + "/actions/runs/13/rerun-failed-jobs")] = \
            lambda r: (self.reruns.append(13) or 201, None)
        self.queue = {"queued": [], "in_progress": []}
        self.routes[("GET", BASE + "/actions/runs")] = lambda r: (200, {"workflow_runs": (
            self.runs if r.query.get("head_sha") == [HEAD] else self.queue.get(r.query.get("status", [""])[0], []))})

    def test_a_job_that_never_got_a_runner_is_rerun_past_the_second_attempt(self):
        self._stuck(attempt=3)
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.reruns, [13])
        self.assertIn("never got a runner (attempt 3 of 5)", out)

    def test_a_job_that_never_got_a_runner_stops_at_the_limit_of_attempts(self):
        self._stuck(attempt=5)
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.reruns, [])
        self.assertIn("in 5 attempts, the limit", out)

    def test_a_job_that_ran_is_not_rerun_past_the_second_attempt(self):
        # Cancelled while running (steps and a runner), failed, and timed out.
        for job in ({"steps": [{"number": 1, "name": "x", "conclusion": "cancelled"}], "runner_id": 7,
                     "runner_name": "GitHub Actions 7"},
                    {"conclusion": "failure"}, {"conclusion": "timed_out"}):
            self._stuck(**job)
            self.reruns.clear()
            code, out, err = self.itm("ci", "demo", "1", "--rerun")
            self.assertEqual(code, 0, err)
            self.assertEqual(self.reruns, [], job)
            self.assertIn("its jobs ran and failed", out)

    def test_one_job_that_ran_among_the_unacquired_ones_keeps_the_rule_of_once(self):
        self._stuck()
        self.routes[("GET", BASE + "/actions/runs/13/jobs")] = (200, {"jobs": [
            {"id": 130, "status": "completed", "conclusion": "cancelled", "steps": [], "labels": ["macos-latest"]},
            {"id": 131, "status": "completed", "conclusion": "failure", "steps": [{"number": 1}],
             "runner_id": 3, "labels": ["ubuntu-latest"]}]})
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.reruns, [])

    def test_it_waits_while_a_job_with_the_same_label_is_queued_or_running(self):
        for status in ("queued", "in_progress"):
            self._stuck()
            self.reruns.clear()
            self.queue[status] = [run(20, "other", status)]
            self.routes[("GET", BASE + "/actions/runs/20/jobs")] = (200, {"jobs": [
                {"id": 200, "status": status, "labels": ["macos-latest"]}]})
            code, out, err = self.itm("ci", "demo", "1", "--rerun")
            self.assertEqual(code, 0, err)
            self.assertEqual(self.reruns, [], status)
            self.assertIn("another job with the runner label macos-latest is queued or running", out)

    def test_a_job_with_another_label_does_not_hold_it_back(self):
        self._stuck()
        self.queue["queued"] = [run(20, "other", "queued")]
        self.routes[("GET", BASE + "/actions/runs/20/jobs")] = (200, {"jobs": [
            {"id": 200, "status": "queued", "labels": ["ubuntu-latest"]}]})
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.reruns, [13])

    def test_an_unreadable_queue_reruns_nothing(self):
        self._stuck()
        self.routes[("GET", BASE + "/actions/runs")] = lambda r: (
            (200, {"workflow_runs": self.runs}) if r.query.get("head_sha") == [HEAD] else (500, {"message": "boom"}))
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.reruns, [])
        self.assertIn("the queue could not be read", out)

    def test_rerun_with_only_green_runs_reruns_nothing_and_says_so(self):
        self.runs = [run(11, "lint", "completed", "success")]
        code, out, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.reruns, [])
        self.assertIn("there are no failed or cancelled runs to rerun", out)

    def test_rerun_on_a_closed_pull_request_is_refused(self):
        self.pr["state"] = "closed"
        code, _, err = self.itm("ci", "demo", "1", "--rerun")
        self.assertEqual(code, 1)
        self.assertIn("is not open", err)
        self.assertNoWrites()

    def test_the_runs_of_the_last_commit_of_main(self):
        self.routes[("GET", BASE)] = (200, {"default_branch": "main"})
        self.routes[("GET", BASE + "/commits/main")] = (200, {"sha": HEAD})
        code, out, err = self.itm("ci", "demo", "--main")
        self.assertEqual(code, 0, err)
        self.assertIn("(the last one of main)", out)
        self.assertIn("(push, run 12", out)

    def test_a_commit_that_github_does_not_confirm_is_refused(self):
        self.routes[("GET", BASE + "/commits/abcdef1")] = (200, {"sha": "1234567" + "0" * 33})
        code, _, err = self.itm("ci", "demo", "--commit", "abcdef1")
        self.assertEqual(code, 1)
        self.assertIn("did not give a valid commit", err)

    def test_wait_exits_with_the_result(self):
        self.runs = [run(10, "test", "completed", "success")]
        self.routes[("GET", BASE + "/actions/runs/10/jobs")] = (200, {"jobs": []})
        code, out, err = self.itm("ci", "demo", "1", "--wait", "--head", HEAD[:7])
        self.assertEqual(code, 0, err)
        self.runs = [run(10, "test", "completed", "failure")]
        code, _, _ = self.itm("ci", "demo", "1", "--wait")
        self.assertEqual(code, 1)

    def test_argument_errors_exit_with_2_before_the_network(self):
        cases = [("x/y", "1"), ("demo",), ("demo", "1x"), ("demo", "1", "--commit", "abcdef1"),
                 ("demo", "--commit", "abcdef1", "--main"), ("demo", "--main", "--rerun"),
                 ("demo", "--commit", "xyz"), ("demo", "--main", "--wait-merge"),
                 ("demo", "1", "--rerun", "--wait"), ("demo", "1", "--wait-merge", "--log"),
                 ("demo", "1", "--head", HEAD), ("demo", "1", "--wait", "--head", "nope"),
                 ("demo", "1", "--lines", "0"), ("demo", "1", "--wait", "--max-wait", "0")]
        for args in cases:
            code, _, err = self.itm("ci", *args)
            self.assertEqual(code, 2, (args, err))
        self.assertEqual(self.gh_server.requests, [])


@needs_git
class PushedInTheCloneTest(GitCase):
    def test_reads_the_commit_itm_push_recorded_only_for_the_same_repo(self):
        repo = self.root / "repos" / "demo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:octo-org/demo.git"],
                       check=True)
        subprocess.run(["git", "-C", str(repo), "config", "branch.fix/1-x.itmpushed", HEAD], check=True)
        gh = Scripted([pr()], [[]])
        self.assertEqual(ci.pushed_in_the_clone(gh, self.root, OWNER, "demo", "1", "demo"), HEAD)
        self.assertIsNone(ci.pushed_in_the_clone(gh, self.root, "other-org", "demo", "1", "demo"))
        self.assertIsNone(ci.pushed_in_the_clone(gh, self.root, OWNER, "demo", "1", "not-cloned"))
