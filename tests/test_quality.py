"""Whether a merge without the person got it right: the log of merges that
itm merge writes (.itm/merges.jsonl), the version and the time to merge of
each autopilot session, and the quality lines of `itm autopilot summary`,
offline and with --quality against the fake GitHub (GET only)."""
import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import __version__, merges, targets
from issue_to_merge.autopilot import rounds, summary as autopilot_summary
from issue_to_merge.github import GitHubError

from .fakegithub import BASE, HEAD, ME, OWNER, REPO
from .gitfixtures import needs_git
from .helpers import write
from .test_merge import MergeCase
from .test_pass import PassCase

FULL = "%s/%s" % (OWNER, REPO)


class HelpersTest(unittest.TestCase):
    def test_hours_between(self):
        self.assertEqual(merges.hours_between("2026-01-01T10:00:00Z", "2026-01-01T12:30:00Z"), 2.5)
        self.assertEqual(merges.hours_between("2026-01-01T12:00:00Z", "2026-01-01T10:00:00Z"), 0.0)
        self.assertIsNone(merges.hours_between(None, "2026-01-01T10:00:00Z"))
        self.assertIsNone(merges.hours_between("yesterday", "2026-01-01T10:00:00Z"))

    def test_median(self):
        self.assertEqual(merges.median([3, None, 1, 2]), 2)
        self.assertEqual(merges.median([1, 4]), 2.5)
        self.assertIsNone(merges.median([None, True, "x"]))

    def test_a_line_that_is_not_an_object_is_skipped(self):
        root = Path(tempfile.mkdtemp(prefix="itm-merges-"))
        self.addCleanup(shutil.rmtree, str(root), ignore_errors=True)
        self.assertEqual(merges.rows(root), [])
        write(merges.log_file(root), '{"pr": 1}\nnot json\n[1]\n{"pr": 2}\n')
        self.assertEqual([row["pr"] for row in merges.rows(root)], [1, 2])

    @needs_git
    def test_the_version_carries_the_commit_of_a_work_folder_in_git(self):
        root = Path(tempfile.mkdtemp(prefix="itm-version-"))
        self.addCleanup(shutil.rmtree, str(root), ignore_errors=True)
        self.assertEqual(merges.version(root), __version__)
        git = ["git", "-C", str(root), "-c", "user.email=dev@example.invalid", "-c", "user.name=Dev"]
        subprocess.run(git[:3] + ["init", "-q"], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "rules"], check=True)
        commit = subprocess.run(git[:3] + ["rev-parse", "--short=12", "HEAD"], check=True,
                                stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
        self.assertEqual(merges.version(root), "%s+%s" % (__version__, commit))


class MergeLogTest(MergeCase):
    """itm merge records each merge in the log."""

    def setUp(self):
        super().setUp()
        self.pr["created_at"] = "2026-01-01T10:00:00Z"
        put = self.routes[("PUT", BASE + "/pulls/5/merge")]

        def merged(request):
            answer = put(request)
            self.pr["merged_at"] = "2026-01-01T13:00:00Z"
            return answer
        self.routes[("PUT", BASE + "/pulls/5/merge")] = merged
        # Three pushes of the branch ran the CI; one of them twice. The
        # controls ask for the runs of the head; the log, for the branch.
        branch_runs = [dict(self.runs[0], head_sha=HEAD)] + [
            dict(self.runs[0], id=50 + n, head_sha=sha, conclusion="failure")
            for n, sha in enumerate(("c" * 40, "d" * 40, "d" * 40), 1)]
        self.routes[("GET", BASE + "/actions/runs")] = lambda q: (200, {
            "workflow_runs": branch_runs if "branch" in q.query else self.runs})
        self.root = self.tmp / "work"

    def test_a_merge_is_recorded(self):
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@5"}):
            self.assertTrue(self.merge()["merged"])
        rows = merges.rows(self.root)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["repo"], row["pr"], row["branch"], row["ci_rounds"], row["hours"]),
                         (FULL, 5, "fix/5-thing", 3, 3.0))
        self.assertEqual((row["version"], row["autopilot"], row["by"]), (__version__, "demo@5", "itm"))
        self.assertEqual((row["opened"], row["merged"]), ("2026-01-01T10:00:00Z", "2026-01-01T13:00:00Z"))
        counted = [r for r in self.gh_server.sent("GET", BASE + "/actions/runs")
                   if r.query.get("branch") == ["fix/5-thing"]]
        self.assertEqual(counted[-1].query.get("event"), ["pull_request"])

    def test_a_dry_run_or_a_refusal_records_nothing(self):
        self.merge(dry_run=True)
        self.files = [{"filename": ".github/workflows/x.yml", "status": "modified"}]
        self.refused(".github")
        self.assertEqual(merges.rows(self.root), [])

    def test_rounds_that_cannot_be_counted_still_record_the_merge(self):
        err = io.StringIO()
        with mock.patch.object(merges, "ci_rounds", side_effect=GitHubError(502, "down")), \
                contextlib.redirect_stderr(err):
            self.assertTrue(self.merge()["merged"])
        self.assertIn("could not be counted", err.getvalue())
        self.assertIsNone(merges.rows(self.root)[0]["ci_rounds"])

    def test_a_log_that_cannot_be_written_does_not_undo_the_merge(self):
        merges.log_file(self.root).mkdir(parents=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertTrue(self.merge()["merged"])
        self.assertIn("not recorded in the log of merges", err.getvalue())
        self.assertEqual(len(self.gh_server.sent("PUT")), 1)


class PersonMergeTest(unittest.TestCase):
    """An own pull request the person merged on GitHub goes into the log once,
    as merged by the person."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="itm-person-"))
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)

    @staticmethod
    def merged_pr(number=8):
        return {"number": number, "title": "Retry", "head": {"ref": "fix/8-retry"}, "merge_commit_sha": "e" * 40,
                "created_at": "2026-01-01T10:00:00Z", "merged_at": "2026-01-01T11:30:00Z",
                "merged_by": {"login": ME}, "user": {"login": ME}}

    def test_recorded_once_with_who_and_when(self):
        self.assertTrue(merges.record_person(None, self.root, FULL, self.merged_pr(), rounds=2))
        self.assertFalse(merges.record_person(None, self.root, FULL.upper(), self.merged_pr(), rounds=2))
        rows = merges.rows(self.root)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["by"], row["merged_by"], row["pr"], row["ci_rounds"], row["hours"]),
                         ("person", ME, 8, 2, 1.5))
        self.assertEqual(row["at"], merges.epoch("2026-01-01T11:30:00Z"))
        self.assertEqual(merges.by(row), "person")

    def test_a_row_of_itm_merge_is_not_duplicated(self):
        merges.record(self.root, {"at": 1, "repo": FULL, "pr": 8})
        self.assertFalse(merges.record_person(None, self.root, FULL, self.merged_pr(), rounds=1))
        self.assertEqual(len(merges.rows(self.root)), 1)

    def test_not_merged_is_not_recorded(self):
        pr = dict(self.merged_pr(), merged_at=None)
        self.assertFalse(merges.record_person(None, self.root, FULL, pr, rounds=1))
        self.assertEqual(merges.rows(self.root), [])

    def test_an_old_row_without_by_is_of_itm(self):
        self.assertEqual(merges.by({"pr": 1}), "itm")
        self.assertEqual(merges.by({"pr": 1, "by": "itm"}), "itm")


class TimeToMergeTest(PassCase):
    """Each session keeps its version and, merged, the time from the issue."""

    def test_a_merged_session_keeps_its_version_and_time_to_merge(self):
        self.issue(7)
        self.fake.items[7]["created_at"] = "2026-01-01T08:00:00Z"
        self.agent_does(7, "merged:12")
        self.run_pass()
        self.assertEqual(self.record(7)["version"], __version__)
        self.finished(7)
        self.routes[("GET", "%s/pulls/12" % BASE)] = lambda r: (200, {
            "number": 12, "merged": True, "base": {"ref": "main"}, "created_at": "2026-01-01T09:00:00Z",
            "merged_at": "2026-01-01T12:30:00Z"})
        self.fake.items[7]["state"], self.fake.items[7]["state_reason"] = "closed", "completed"
        self.run_pass()
        row = self.history()[-1]
        self.assertEqual((row["end"], row["version"], row["merged_at"], row["hours_to_merge"]),
                         ("merged", __version__, "2026-01-01T12:30:00Z", 4.5))

    def test_without_the_times_it_still_closes(self):
        self.issue(7)
        self.agent_does(7, "merged:12")
        self.run_pass()
        self.finished(7)
        self.pull(12)
        self.fake.items[7]["state"], self.fake.items[7]["state_reason"] = "closed", "completed"
        self.run_pass()
        row = self.history()[-1]
        self.assertEqual((row["end"], row["hours_to_merge"]), ("merged", None))
        self.assertTrue(self.record(7)["closed"])


class QualityTest(PassCase):
    """The quality lines of the summary."""

    def history_row(self, number, pr, kind="issue", end="merged", version="0.2.0", hours=2.0, ago=0):
        rounds._append(rounds.history_file(self.root), {
            "at": int(time.time()) - ago, "repo": FULL, "number": number, "kind": kind, "end": end, "pr": pr,
            "minutes": 10, "version": version, "merged_at": "2026-01-02T00:00:00Z", "hours_to_merge": hours})

    def log_row(self, pr, rounds_=1, hours=1.0, version="0.2.0", ago=0):
        merges.record(self.root, {"at": int(time.time()) - ago, "repo": FULL, "pr": pr, "ci_rounds": rounds_,
                                  "hours": hours, "version": version, "merged": "2026-01-02T00:00:00Z"})

    def summary(self, gh=None, days=7):
        lines = []
        autopilot_summary.summary(self.root, days, out=lines.append, gh=gh)
        return lines

    def quality(self, lines, which):
        return [line for line in lines if line.startswith("Quality, %s" % which)]

    def test_offline_from_the_history_and_the_log(self):
        self.history_row(7, 12, hours=2.0)
        self.history_row(8, 13, hours=5.0, version="0.3.0")
        self.history_row(12, 30, kind="revert")  # the revert of #12: not judged itself
        self.history_row(9, None, end="needs-person")
        self.log_row(12, rounds_=1, hours=1.0)
        self.log_row(13, rounds_=2, hours=3.0, version="0.3.0")
        self.log_row(14, rounds_=4, hours=6.0, ago=30 * 86400)  # out of the period
        lines = self.summary()
        autopilot = self.quality(lines, "merged by the autopilot alone")
        self.assertEqual(autopilot, ["Quality, merged by the autopilot alone: 2 merged, 1 reverted (demo#12), "
                                     "bugs not looked at (--quality); CI rounds 1.5 on average; issue to merge "
                                     "3.5 h median"])
        everything = self.quality(lines, "everything itm merge merged")
        self.assertEqual(everything, ["Quality, everything itm merge merged: 2 merged, 1 reverted (demo#12), "
                                      "bugs not looked at (--quality); CI rounds 1.5 on average; pull request to "
                                      "merge 2.0 h median"])
        self.assertIn("  version 0.2.0: 1 merged, 1 reverted (demo#12), bugs not looked at (--quality); CI rounds "
                      "1.0 on average; issue to merge 2.0 h median", lines)
        self.assertIn("  version 0.3.0: 1 merged, 0 reverted, bugs not looked at (--quality); CI rounds 2.0 on "
                      "average; issue to merge 5.0 h median", lines)
        self.assertEqual([r for r in self.gh_server.requests], [], "without --quality nothing is asked")

    def test_what_the_person_merged_after_a_stop_is_not_the_autopilots(self):
        self.history_row(7, 12)
        merges.record(self.root, {"at": int(time.time()), "repo": FULL, "pr": 12, "hours": 1.0, "by": "person"})
        lines = self.summary()
        self.assertEqual(self.quality(lines, "merged by the autopilot"), [])
        self.assertEqual(len(self.quality(lines, "what the person merged")), 1)

    def test_one_version_is_not_split(self):
        self.log_row(12)
        self.log_row(13)
        lines = self.summary()
        self.assertEqual(len(self.quality(lines, "everything")), 1)
        self.assertFalse(any(line.startswith("  version") for line in lines))
        self.assertEqual(self.quality(lines, "merged by the autopilot"), [])

    def test_nothing_merged_shows_no_quality(self):
        self.history_row(9, None, end="needs-person")
        self.assertFalse(any(line.startswith("Quality") for line in self.summary()))

    def timeline(self, number, events):
        self.routes[("GET", "%s/issues/%d/timeline" % (BASE, number))] = lambda r: (200, events)

    @staticmethod
    def mention(number, title, created, labels=(), merged_pull=None):
        source = {"number": number, "title": title, "created_at": created, "labels": [{"name": n} for n in labels]}
        if merged_pull is not None:
            source["pull_request"] = {"merged_at": "2026-01-03T00:00:00Z" if merged_pull else None}
        return {"event": "cross-referenced", "source": {"issue": source}}

    def test_with_quality_it_reads_bugs_and_reverts_on_github(self):
        self.history_row(7, 12)
        self.log_row(12)
        self.log_row(13)
        self.log_row(14)
        self.fake.pull(12)
        self.fake.pull(13)
        self.fake.pull(14, labels=["revert"])
        self.timeline(12, [
            self.mention(40, "It breaks", "2026-01-05T00:00:00Z", labels=["bug"]),
            self.mention(41, "Older", "2026-01-01T00:00:00Z", labels=["bug"]),  # before the merge
            self.mention(42, "Not a bug", "2026-01-05T00:00:00Z", labels=["enhancement"]),
            {"event": "labeled", "label": {"name": "bug"}}])
        self.timeline(13, [self.mention(50, "Revert \"Thirteen\"", "2026-01-04T00:00:00Z", merged_pull=True),
                           self.mention(51, "Revert later", "2026-01-04T00:00:00Z", merged_pull=False)])
        self.timeline(14, [])
        lines = self.summary(gh=self.gh_server.client())
        self.assertEqual(self.quality(lines, "merged by the autopilot alone"), [
            "Quality, merged by the autopilot alone: 1 merged, 0 reverted, 1 with a bug after (demo#12 by #40); "
            "CI rounds 1.0 on average; issue to merge 2.0 h median"])
        self.assertEqual(self.quality(lines, "everything itm merge merged"), [
            "Quality, everything itm merge merged: 3 merged, 2 reverted (demo#13, demo#14), 1 with a bug after "
            "(demo#12 by #40); CI rounds 1.0 on average; pull request to merge 1.0 h median"])
        self.assertEqual(self.writes(), [], "--quality only reads")
        asked = [r.path for r in self.gh_server.requests if r.path.endswith("/timeline")]
        self.assertEqual(sorted(asked), sorted(set(asked)), "once per pull request")

    def test_with_quality_what_github_said_is_kept_for_the_targets(self):
        self.log_row(12)
        self.log_row(13)
        self.fake.pull(12)
        self.fake.pull(13, labels=["revert"])
        self.timeline(12, [self.mention(40, "It breaks", "2026-01-05T00:00:00Z", labels=["bug"])])
        self.timeline(13, [])
        lines = self.summary(gh=self.gh_server.client())
        self.assertEqual(targets.remembered(self.root), {
            (FULL.lower(), 12): {"reverted": False, "bugs": [40], "looked": mock.ANY},
            (FULL.lower(), 13): {"reverted": True, "bugs": [], "looked": mock.ANY}})
        self.assertIn("  Quality: reverted or with a bug after 2 of 2 (100%) judged against 0 of 0.", lines)
        offline = self.summary()
        self.assertIn("  Quality: reverted or with a bug after 2 of 2 (100%) judged against 0 of 0.", offline)

    def test_a_pull_request_that_cannot_be_read_is_said(self):
        self.log_row(12)
        self.log_row(13)
        self.fake.pull(13)
        self.timeline(13, [])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            lines = self.summary(gh=self.gh_server.client())
        self.assertIn("pull request %s#12 could not be read on GitHub" % FULL, err.getvalue())
        self.assertEqual(self.quality(lines, "everything"), [
            "Quality, everything itm merge merged: 2 merged, 0 reverted, 0 with a bug after; CI rounds 1.0 on "
            "average; pull request to merge 1.0 h median"])

    def test_the_persons_merges_are_measured_apart(self):
        self.log_row(12)
        merges.record(self.root, {"at": int(time.time()), "repo": FULL, "pr": 20, "ci_rounds": 3, "hours": 8.0,
                                  "version": "0.2.0", "merged": "2026-01-02T00:00:00Z", "by": "person"})
        lines = self.summary()
        self.assertEqual(self.quality(lines, "everything itm merge merged"), [
            "Quality, everything itm merge merged: 1 merged, 0 reverted, bugs not looked at (--quality); CI rounds "
            "1.0 on average; pull request to merge 1.0 h median"])
        self.assertEqual(self.quality(lines, "what the person merged on GitHub"), [
            "Quality, what the person merged on GitHub: 1 merged, 0 reverted, bugs not looked at (--quality); CI "
            "rounds 3.0 on average; pull request to merge 8.0 h median"])

    def test_with_quality_it_catches_up_the_persons_merges(self):
        self.log_row(12)
        self.fake.pull(12)
        self.timeline(12, [])
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 30 * 86400))
        searched = []
        self.routes[("GET", "/user")] = lambda r: (200, {"login": ME})

        def search(request):
            searched.append(request.query["q"][0])
            if not request.query["q"][0].startswith("repo:%s " % FULL):
                return 200, {"total_count": 0, "items": []}
            return 200, {"total_count": 3, "items": [{"number": 12}, {"number": 21}, {"number": 22}]}
        self.routes[("GET", "/search/issues")] = search
        pulls = {21: dict(PersonMergeTest.merged_pr(21), merged_at=recent),
                 22: dict(PersonMergeTest.merged_pr(22), merged_at=old)}  # before the period: left out
        for number, data in pulls.items():
            self.routes[("GET", "%s/pulls/%d" % (BASE, number))] = lambda r, data=data: (200, data)
        self.fake.pull(21)
        self.timeline(21, [])
        self.routes[("GET", BASE + "/actions/runs")] = lambda r: (200, {"workflow_runs": []})
        lines = self.summary(gh=self.gh_server.client())
        self.assertIn("The log of merges took 1 pull request merged by the person on GitHub.", lines)
        self.assertTrue(any("author:%s" % ME in q and "is:merged" in q for q in searched))
        person = [row for row in merges.rows(self.root) if row.get("by") == "person"]
        self.assertEqual([row["pr"] for row in person], [21])
        self.assertEqual(self.quality(lines, "what the person merged on GitHub"), [
            "Quality, what the person merged on GitHub: 1 merged, 0 reverted, 0 with a bug after; CI rounds 0.0 on "
            "average; pull request to merge %s h median" % ("%.1f" % person[0]["hours"])])
        self.assertEqual(self.writes(), [], "on GitHub it only reads")
        self.summary(gh=self.gh_server.client())
        self.assertEqual(len([row for row in merges.rows(self.root) if row.get("by") == "person"]), 1,
                         "a second catch-up adds nothing")

    def test_a_repo_that_cannot_be_searched_is_said(self):
        self.log_row(12)
        self.fake.pull(12)
        self.timeline(12, [])
        self.routes[("GET", "/user")] = lambda r: (200, {"login": ME})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            lines = self.summary(gh=self.gh_server.client())
        self.assertIn("the merges of %s could not be read on GitHub" % FULL, err.getvalue())
        self.assertEqual(len(self.quality(lines, "everything itm merge merged")), 1)

    def test_the_command_with_quality(self):
        self.log_row(12)
        self.fake.pull(12)
        self.timeline(12, [])
        code, out, err = self.itm("autopilot", "summary", "--quality")
        self.assertEqual(code, 0, err)
        self.assertIn("Quality, everything itm merge merged: 1 merged, 0 reverted, 0 with a bug after", out)
        code, out, err = self.itm("autopilot", "summary")
        self.assertIn("bugs not looked at (--quality)", out)
        self.assertEqual(self.writes(), [])


if __name__ == "__main__":
    unittest.main()
