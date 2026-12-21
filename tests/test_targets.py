"""The targets of the quality report (targets.py): speed and quality over the
last 30 days against the 30 before, the quadrant of the two by two, the wait
for the person and the classifier in shadow, from a fixture log of merges,
history and decisions; and the cache of what GitHub said."""
import json
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from issue_to_merge import classify, merges, targets

from .helpers import write

NOW = 1800000000
DAY = 86400
REPO = "octo-org/demo"
OTHER = "octo-org/other"


class TargetsCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="itm-targets-"))
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)
        self.history = []
        self.seen = {}
        self.next = 100
        # A catch-up of the person's merges that covers both windows.
        targets.remember_catch_up(self.root, NOW - 61 * DAY, now=NOW)

    def merge(self, days_ago, by="itm", bad=False, hours=2.0, ci=1, repo=REPO, classified=None, looked=True):
        self.next += 1
        row = {"at": NOW - days_ago * DAY, "repo": repo, "pr": self.next, "hours": hours, "ci_rounds": ci,
               "by": by}
        if classified is not None:
            row["classified"] = classified
        merges.record(self.root, row)
        if looked:
            self.seen[(repo.lower(), self.next)] = {"reverted": False, "bugs": [900 + self.next] if bad else []}
        return self.next

    def window(self, days_ago, alone, person, bad=0, hours=2.0, ci=1):
        """alone + person merged, `bad` of the first ones with a bug after."""
        for n in range(alone + person):
            self.merge(days_ago, by="itm" if n < alone else "person", bad=n < bad, hours=hours, ci=ci)

    def report(self):
        lines = []
        targets.report(self.root, NOW, self.history, self.seen, out=lines.append)
        return lines

    def line(self, lines, start):
        found = [line for line in lines if line.strip().startswith(start)]
        self.assertEqual(len(found), 1, lines)
        return found[0].strip()


class QuadrantTest(TargetsCase):
    def test_faster_and_the_same_quality_keeps_going(self):
        self.window(40, alone=4, person=6)
        self.window(10, alone=8, person=2)
        lines = self.report()
        self.assertEqual(lines[0], "Targets, the last 30 days against the 30 before (from %s):"
                         % targets._day(NOW - 60 * DAY))
        self.assertEqual(self.line(lines, "Speed:"), "Speed: merged without the person 8 of 10 (80%) against 4 of "
                         "10 (40%); pull request to merge 2.0 h median against 2.0 h.")
        self.assertEqual(self.line(lines, "octo-org/demo:"), "octo-org/demo: 8 of 10 (80%) against 4 of 10 (40%)")
        self.assertFalse(any("caught up" in line for line in lines))
        self.assertEqual(self.line(lines, "Quality:"), "Quality: reverted or with a bug after 0 of 10 (0%) judged "
                         "against 0 of 10 (0%).")
        self.assertEqual(self.line(lines, "Two by two:"), "Two by two: faster, quality the same: keep going.")

    def test_faster_and_worse_adds_tests_for_what_got_through(self):
        self.window(40, alone=4, person=6)
        self.window(10, alone=8, person=2, bad=2)
        self.assertEqual(self.line(self.report(), "Two by two:"), (
            "Two by two: faster, quality worse: add tests or controls for what got through (demo#111, demo#112): "
            "the retro of each one, in the improvements flow."))

    def test_slower_and_the_same_looks_for_the_bottleneck(self):
        self.window(40, alone=8, person=2, ci=1)
        self.window(10, alone=3, person=7, ci=3)
        self.history = [{"at": NOW - 10 * DAY, "end": "merged", "catch_up": {"sync_main": 4}},
                        {"at": NOW - 40 * DAY, "end": "merged", "catch_up": {"sync_main": 1}}]
        self.assertEqual(self.line(self.report(), "Two by two:"), (
            "Two by two: slower, quality the same: look for the new bottleneck: CI rounds 3.0 on average against "
            "1.0; sync-main 4 against 1 in the autopilot sessions; waiting for the person no time median against "
            "no time."))

    def test_a_longer_median_alone_is_slower(self):
        self.window(40, alone=5, person=5, hours=2.0)
        self.window(10, alone=5, person=5, hours=3.0)
        self.assertTrue(self.line(self.report(), "Two by two:").startswith("Two by two: slower, quality the same"))

    def test_slower_and_worse_tightens(self):
        self.window(40, alone=8, person=2)
        self.window(10, alone=3, person=7, bad=3)
        self.assertEqual(self.line(self.report(), "Two by two:"), (
            "Two by two: slower, quality worse: tighten: more goes to the person (fewer kinds the session merges, "
            "reserved paths) until it recovers."))

    def test_too_little_data_is_said(self):
        self.window(40, alone=8, person=2)
        self.window(10, alone=3, person=2)
        self.assertEqual(self.line(self.report(), "Two by two:"), (
            "Two by two: too little data to compare (at least 10 merged and 10 judged in each window; now 5 "
            "merged, 5 judged; before 10 merged, 10 judged)."))

    def test_not_judged_is_too_little_and_says_how_to_look(self):
        self.window(40, alone=8, person=2)
        for _ in range(5):
            self.merge(10, looked=False)
        for _ in range(5):
            self.merge(3)  # clean, but looked at 3 days after the merge
        lines = self.report()
        self.assertEqual(self.line(lines, "Quality:"), (
            "Quality: reverted or with a bug after 0 of 0 judged against 0 of 10 (0%); 10 merged not judged: never "
            "looked at, or looked at less than 7 days after the merge (itm autopilot summary --quality --days 60 "
            "looks again)."))
        self.assertTrue(self.line(lines, "Two by two:").startswith("Two by two: too little data"))

    def test_a_revert_session_judges_without_github(self):
        pr = self.merge(5, looked=False)
        self.history = [{"at": NOW - 4 * DAY, "repo": REPO, "number": pr, "kind": "revert", "end": "merged"}]
        self.assertEqual(self.line(self.report(), "Quality:"), (
            "Quality: reverted or with a bug after 1 of 1 (100%) judged against 0 of 0."))

    def test_per_repo(self):
        self.window(35, alone=1, person=1)
        self.merge(5, repo=OTHER)
        self.merge(5, repo="someone/demo")
        lines = self.report()
        self.assertEqual(self.line(lines, "octo-org/demo:"), "octo-org/demo: 0 of 0 against 1 of 2 (50%)")
        self.assertEqual(self.line(lines, "octo-org/other:"), "octo-org/other: 1 of 1 (100%) against 0 of 0")
        self.assertEqual(self.line(lines, "someone/demo:"), "someone/demo: 1 of 1 (100%) against 0 of 0")

    def test_without_a_catch_up_of_both_windows_it_does_not_compare(self):
        self.window(40, alone=4, person=6)
        self.window(10, alone=8, person=2)
        targets.caught_up_file(self.root).unlink()
        lines = self.report()
        self.assertEqual(self.line(lines, "The person's merges"), (
            "The person's merges are caught up in no run yet: the share without the person counts only what was "
            "caught up (itm autopilot summary --quality --days 60 covers both windows)."))
        self.assertEqual(self.line(lines, "Two by two:"), "Two by two: too little data to compare: the person's "
                         "merges are not caught up in both windows.")
        # Weekly catch-ups back 7 days, one after the other, cover from the
        # first one; a gap between them cuts the span.
        for week in range(9):
            targets.remember_catch_up(self.root, NOW - (week + 1) * 7 * DAY, now=NOW - week * 7 * DAY)
        self.assertEqual(targets.caught_up(self.root), (NOW - 63 * DAY, NOW))
        self.assertEqual(self.line(self.report(), "Two by two:"), "Two by two: faster, quality the same: keep "
                         "going.")
        targets.caught_up_file(self.root).unlink()
        targets.remember_catch_up(self.root, NOW - 63 * DAY, now=NOW - 40 * DAY)
        targets.remember_catch_up(self.root, NOW - 7 * DAY, now=NOW)
        self.assertEqual(targets.caught_up(self.root), (NOW - 7 * DAY, NOW))
        self.assertIn("caught up from %s to %s" % (targets._day(NOW - 7 * DAY), targets._day(NOW)),
                      self.line(self.report(), "The person's merges"))

    def test_a_revert_pull_request_is_not_counted(self):
        reverted = self.merge(10, bad=False)
        revert = self.merge(9)
        self.history = [{"at": NOW - 9 * DAY, "repo": REPO, "number": reverted, "pr": revert, "kind": "revert",
                         "end": "merged"}]
        self.assertEqual(self.line(self.report(), "Speed:"), "Speed: merged without the person 1 of 1 (100%) "
                         "against 0 of 0; pull request to merge 2.0 h median against no time.")

    def test_two_rows_of_one_pull_request_count_once(self):
        pr = self.merge(10)
        merges.record(self.root, {"at": NOW - 10 * DAY, "repo": REPO, "pr": pr, "hours": 2.0, "by": "itm"})
        self.assertIn("1 of 1 (100%)", self.line(self.report(), "Speed:"))

    def test_a_median_of_zero_needs_half_an_hour_more(self):
        self.window(40, alone=5, person=5, hours=0.0)
        self.window(10, alone=5, person=5, hours=0.1)
        self.assertTrue(self.line(self.report(), "Two by two:").startswith("Two by two: the same, quality"))

    def test_exactly_the_margin_is_the_same(self):
        for _ in range(20):
            self.merge(40, by="person")
        for _ in range(20):
            self.merge(10, by="person")
        self.merge(10)  # 1 of 21 (5 points) without the person
        self.assertTrue(self.line(self.report(), "Two by two:").startswith("Two by two: the same, quality"))

    def test_broken_rows_do_not_stop_it(self):
        merges.record(self.root, {"at": 1e300, "repo": REPO, "pr": 1})
        merges.record(self.root, {"at": float("inf"), "repo": REPO, "pr": 2})
        classify.decisions_file(self.root).parent.mkdir(parents=True, exist_ok=True)
        write(classify.decisions_file(self.root), json.dumps(
            {"at": NOW, "key": [2, REPO, 3, "h", ["x"], {"y": 1}], "decision": {"decision": "session"}}) + "\n")
        from issue_to_merge.commands import classify as classify_command
        write(classify_command.evaluations_file(self.root), '{"at": 1e300}\n')
        write(targets.caught_up_file(self.root), '{"at": 1e300, "since": 1}\n')
        self.merge(10, by="person")
        lines = self.report()
        self.assertIn("  Last evaluation: none (itm classify evaluate).", lines)

    def test_older_than_the_two_windows_shows_nothing(self):
        self.window(70, alone=1, person=1)
        self.assertEqual(self.report(), [])


class WaitingForThePersonTest(TargetsCase):
    def keep(self, pr, at, decision="person", digest="a" * 16, model="m1", repo=REPO, head="h" * 40,
             answered=None):
        with open(str(classify.decisions_file(self.root)), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": at, "key": [2, repo.lower(), pr, head, digest, model],
                                     "decision": {"decision": decision, "kinds": ["code"], "reason": "r",
                                                  "model": answered or model, "digest": digest,
                                                  "error": None}}) + "\n")

    def setUp(self):
        super().setUp()
        classify.decisions_file(self.root).parent.mkdir(parents=True, exist_ok=True)
        patcher = mock.patch.object(targets, "current_model", return_value="m1")
        patcher.start()
        self.addCleanup(patcher.stop)

    def approve(self, digest=None, model="m1", reason="held-out 2026-12-17: 150 pull requests"):
        (self.root / classify.APPROVALS).parent.mkdir(parents=True, exist_ok=True)
        with open(str(self.root / classify.APPROVALS), "a", encoding="utf-8") as handle:
            handle.write("%s\t%s\t%s\n" % (digest or classify.digest(), model, reason))

    def test_from_the_last_hand_over_before_the_merge(self):
        late = self.merge(5, by="person")
        merged = NOW - 5 * DAY
        self.keep(late, merged - 9 * 3600, head="a" * 40)  # an older head
        self.keep(late, merged - 3 * 3600, head="b" * 40)  # the last head, first handed over
        self.keep(late, merged - 3600, head="b" * 40, digest="c" * 16)  # asked again: new instructions
        self.keep(late, merged + 3600, decision="session")  # an evaluation after the merge
        self.history = [{"at": merged - 5 * 3600, "repo": REPO, "pr": late, "end": "needs-person"},
                        {"at": merged - 2 * 3600, "repo": REPO, "pr": late, "end": "resumed"},
                        {"at": merged + 2 * 3600, "repo": REPO, "pr": late, "end": "needs-person"}]
        other = self.merge(5, by="person")
        self.history.append({"at": NOW - 5 * DAY - 3600, "repo": REPO, "pr": other, "end": "needs-person"})
        self.merge(5, by="person")  # never handed over
        self.merge(40, by="person")
        self.assertEqual(self.line(self.report(), "Waiting for the person:"), (
            "Waiting for the person: ready to merge 2.0 h median (2 of 3 with a hand-over) against no time "
            "(0 of 1)."))

    def test_the_classifier_in_shadow_against_who_merged_and_after(self):
        shadow = {"decision": "session", "shadow": True}
        self.merge(10, classified=shadow)
        self.merge(10, classified=shadow, bad=True)
        self.merge(10, classified=shadow, looked=False)
        self.merge(10, classified={"decision": "person", "shadow": True})
        self.merge(10, classified={"decision": "session", "shadow": False})  # approved: it decided
        self.merge(10)  # no decision
        person = self.merge(10, by="person")
        self.keep(person, NOW - 11 * DAY, decision="session")
        approved = self.merge(10, by="person")
        self.keep(approved, NOW - 11 * DAY, decision="session", digest="b" * 16)
        write(self.root / classify.APPROVALS, "%s\tm1\theld-out\n" % ("b" * 16))
        evaluated = self.merge(10, by="person")
        self.keep(evaluated, NOW - 9 * DAY, decision="session")  # itm classify evaluate, after the merge
        refused = self.merge(10, by="person")
        self.keep(refused, NOW - 11 * DAY, decision="person")
        self.merge(40, classified=shadow)  # the window before
        from issue_to_merge.commands import classify as classify_command
        write(classify_command.evaluations_file(self.root),
              json.dumps({"at": NOW - 2 * DAY, "part": "held-out", "digest": "a" * 16, "model": "m1",
                          "passed": False}) + "\n")
        lines = self.report()
        day = targets._day(NOW - 10 * DAY)
        start = lines.index(
            "Classifier in shadow, the last 30 days: the window holds both states: 6 merged pull requests in "
            "shadow (merged %s to %s) and 2 merged pull requests deciding (merged %s to %s) (what it decided or "
            "would decide, who merged it, what happened after):" % (day, day, day, day))
        self.assertEqual(lines[start + 1:], [
            "  In shadow:",
            "    session, merged by itm merge: 3 (1 with a bug after, 1 clean, 1 not looked at)",
            "    session, merged by the person: 1 (1 clean)",
            "    person, merged by itm merge: 1 (1 clean)",
            "    person, merged by the person: 1 (1 clean)",
            "  Deciding:",
            "    session, merged by itm merge: 1 (1 clean)",
            "    session, merged by the person: 1 (1 clean)",
            "  Last evaluation: %s, held-out, it did not pass (instructions %s, model m1)." % (
                targets._day(NOW - 2 * DAY), "a" * 16)])

    def asked(self):
        """A pull request of the window before, asked with these instructions:
        m1 answers them."""
        pr = self.merge(40, by="person")
        self.keep(pr, NOW - 41 * DAY, digest=classify.digest())

    def approved_title(self):
        return ("Classifier deciding (catalog/classify.tsv approves the instructions %s with m1: held-out "
                "2026-12-17: 150 pull requests)" % classify.digest())

    def test_approved_the_title_says_it_decides_and_names_the_approval(self):
        self.approve()
        self.merge(5, classified={"decision": "session", "shadow": False})
        self.merge(5, classified={"decision": "person", "shadow": False}, bad=True)
        person = self.merge(5, by="person")
        self.keep(person, NOW - 6 * DAY, decision="person", digest=classify.digest())
        lines = self.report()
        start = lines.index("%s, the last 30 days: 3 merged pull requests with a decision (what it decided, who "
                            "merged it, what happened after):" % self.approved_title())
        self.assertEqual(lines[start + 1:start + 4], [
            "  session, merged by itm merge: 1 (1 not looked at)",
            "  person, merged by itm merge: 1 (1 with a bug after)",
            "  person, merged by the person: 1 (1 not looked at)"])
        self.assertFalse([line for line in lines if "in shadow" in line], lines)

    def test_approved_without_decisions_still_names_the_approval(self):
        self.approve()
        self.asked()
        self.window(5, alone=1, person=1)
        self.assertIn("%s, the last 30 days: no merged pull request carries a decision." % self.approved_title(),
                      self.report())

    def test_an_approval_of_other_instructions_or_model_stays_in_shadow(self):
        self.approve(model="m2")
        self.approve(digest="b" * 16)
        self.merge(5, classified={"decision": "session", "shadow": True})
        asked = self.merge(40, by="person")
        self.keep(asked, NOW - 41 * DAY, digest=classify.digest())  # m1 answers these instructions
        lines = self.report()
        self.assertIn("Classifier in shadow, the last 30 days: 1 merged pull request with a decision (what it would "
                      "decide, who merged it, what happened after):", lines)
        self.assertFalse([line for line in lines if line.startswith("Classifier deciding")], lines)

    def test_the_approval_names_the_model_that_answered_not_its_alias(self):
        # itm merge asks with the alias of the catalog (m1) and compares the
        # model that answered, the one an approval names.
        self.approve(model="vendor-m1-2026", reason="held-out")
        older = self.merge(40, by="person")
        self.keep(older, NOW - 50 * DAY, digest=classify.digest(), answered="vendor-m1-2025")
        self.keep(older, NOW - 45 * DAY, digest=classify.digest(), model="m9", answered="vendor-m9")  # other alias
        later = self.merge(40, by="person")
        self.keep(later, NOW - 41 * DAY, digest=classify.digest(), answered="vendor-m1-2026")
        self.assertTrue([line for line in self.report() if line.startswith(
            "Classifier deciding (catalog/classify.tsv approves the instructions %s with vendor-m1-2026: held-out)"
            % classify.digest())])

    def test_another_model_answering_is_in_shadow(self):
        self.approve(model="vendor-m1-2026")
        asked = self.merge(40, by="person")
        self.keep(asked, NOW - 41 * DAY, digest=classify.digest(), answered="vendor-m1-2027")
        self.assertTrue([line for line in self.report() if line.startswith("Classifier in shadow, the last 30 days")])

    def test_a_malformed_approvals_file_stays_in_shadow(self):
        write(self.root / classify.APPROVALS, "not a row\n")
        self.merge(5, classified={"decision": "session", "shadow": True})
        self.assertTrue([line for line in self.report() if line.startswith("Classifier in shadow, the last 30 days")])

    def never_asked_title(self, models, reasons):
        return ("Classifier approved, not asked yet (catalog/classify.tsv approves the instructions %s with %s: %s; "
                "it decides once one of them answers), the last 30 days: no merged pull request carries a decision."
                % (classify.digest(), models, reasons))

    def test_never_asked_is_neither_deciding_nor_in_shadow(self):
        self.approve(model="m2", reason="second")
        self.approve(reason="first")
        self.approve(digest="b" * 16, model="m3")
        self.window(5, alone=1, person=0)
        self.assertIn(self.never_asked_title("m1 or m2", "first; second"), self.report())

    def test_an_unknown_current_model_is_not_asked_yet(self):
        self.approve()
        asked = self.merge(40, by="person")
        self.keep(asked, NOW - 41 * DAY, digest=classify.digest())
        self.window(5, alone=1, person=0)
        with mock.patch.object(targets, "current_model", return_value=None):
            lines = self.report()
        self.assertIn(self.never_asked_title("m1", "held-out 2026-12-17: 150 pull requests"), lines)

    def test_what_the_person_merged_counts_by_the_model_that_answered(self):
        # Kept with the alias m1, answered by vendor-m1-2026, which the
        # catalog approves: deciding, as itm merge would have judged it.
        self.approve(model="vendor-m1-2026", reason="held-out")
        person = self.merge(10, by="person")
        self.keep(person, NOW - 11 * DAY, decision="person", digest=classify.digest(), answered="vendor-m1-2026")
        other = self.merge(10, by="person")
        self.keep(other, NOW - 11 * DAY, decision="person", digest=classify.digest(), answered="vendor-m1-2025")
        lines = self.report()
        start = [n for n, line in enumerate(lines) if line.startswith("Classifier ")][0]
        self.assertEqual(lines[start + 1:start + 5], [
            "  In shadow:",
            "    person, merged by the person: 1 (1 clean)",
            "  Deciding:",
            "    person, merged by the person: 1 (1 clean)"])

    def test_without_the_approval_deciding_rows_say_it_is_gone(self):
        self.merge(10, classified={"decision": "session", "shadow": False})
        self.assertIn("Classifier in shadow, the last 30 days: 1 merged pull request with a decision, all deciding, "
                      "under an approval it no longer has (what it decided, who merged it, what happened after):",
                      self.report())

    def test_approved_with_only_decisions_from_before_says_they_were_in_shadow(self):
        self.approve()
        self.asked()
        self.merge(20, classified={"decision": "session", "shadow": True})
        self.assertIn("%s, the last 30 days: 1 merged pull request with a decision, all in shadow, before the "
                      "approval (what it would decide, who merged it, what happened after):" % self.approved_title(),
                      self.report())

    def test_a_window_across_the_approval_is_split_by_the_dates_of_the_merges(self):
        self.approve()
        self.merge(25, classified={"decision": "session", "shadow": True})
        self.merge(20, classified={"decision": "person", "shadow": True})
        self.merge(8, classified={"decision": "session", "shadow": False})
        person = self.merge(3, by="person")
        self.keep(person, NOW - 4 * DAY, decision="person", digest=classify.digest())
        lines = self.report()
        start = lines.index(
            "%s, the last 30 days: the window crosses the approval: 2 merged pull requests in shadow (merged %s to "
            "%s) and 2 merged pull requests deciding (merged %s to %s) (what it decided or would decide, who merged "
            "it, what happened after):" % (self.approved_title(), targets._day(NOW - 25 * DAY),
                                         targets._day(NOW - 20 * DAY), targets._day(NOW - 8 * DAY),
                                         targets._day(NOW - 3 * DAY)))
        self.assertEqual(lines[start + 1:start + 7], [
            "  In shadow:",
            "    session, merged by itm merge: 1 (1 clean)",
            "    person, merged by itm merge: 1 (1 clean)",
            "  Deciding:",
            "    session, merged by itm merge: 1 (1 clean)",
            "    person, merged by the person: 1 (1 not looked at)"])

    def test_a_log_without_classifier_decisions(self):
        self.window(5, alone=2, person=1)
        lines = self.report()
        self.assertIn("Classifier in shadow, the last 30 days: no merged pull request carries a decision.", lines)
        self.assertEqual(lines[-1], "  Last evaluation: none (itm classify evaluate).")


class AftermathCacheTest(TargetsCase):
    def test_what_github_said_is_kept_and_read_later(self):
        first = self.merge(5, looked=False)
        second = self.merge(40, looked=False)
        targets.remember(self.root, {(REPO, first): {"reverted": False, "bugs": [7]}, (REPO, second): None}, now=NOW)
        targets.remember(self.root, {(REPO, second): {"reverted": False, "bugs": []}}, now=NOW - DAY)
        targets.remember(self.root, {(REPO, second): {"reverted": True, "bugs": []}}, now=NOW)
        self.assertEqual(targets.remembered(self.root), {
            (REPO, first): {"reverted": False, "bugs": [7], "looked": NOW},
            (REPO, second): {"reverted": True, "bugs": [], "looked": NOW}})
        self.assertEqual(len(targets.aftermath_file(self.root).read_text().splitlines()), 2, "one row each")
        self.assertEqual(self.line(self.report(), "Quality:"), (
            "Quality: reverted or with a bug after 1 of 1 (100%) judged against 1 of 1 (100%)."))

    def test_this_run_wins_over_the_cache(self):
        pr = self.merge(10, looked=False)
        targets.remember(self.root, {(REPO, pr): {"reverted": False, "bugs": [7]}}, now=NOW - DAY)
        self.seen[(REPO, pr)] = {"reverted": False, "bugs": []}
        self.assertEqual(self.line(self.report(), "Quality:"), (
            "Quality: reverted or with a bug after 0 of 1 (0%) judged against 0 of 0."))

    def test_a_broken_cache_line_is_skipped(self):
        write(targets.aftermath_file(self.root), "not json\n[1]\n{\"pr\": \"x\", \"bugs\": []}\n")
        self.assertEqual(targets.remembered(self.root), {})

