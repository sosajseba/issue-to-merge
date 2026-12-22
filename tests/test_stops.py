"""The stops of the autopilot sessions (stops.py): their causes, the ones a
session only asked in its terminal, and the share the issue could have
avoided."""
import json
import os
import time
import unittest
from unittest import mock

from issue_to_merge import agents, finish, merges, stops
from issue_to_merge.autopilot import rounds, summary as autopilot_summary

from .helpers import ROOT, write
from .fakegithub import OWNER
from .test_agents import Folder
from .test_pass import PassCase

ASK = "I stopped.\n\nFOR THE PERSON: may I touch infra/?"
MARKS = ("FOR THE PERSON:",)


def stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


class RulesTest(unittest.TestCase):
    def test_the_list_of_the_rules_is_the_one_of_the_command(self):
        with open(os.path.join(ROOT, "src", "issue_to_merge", "rules", "flows", "autopilot.md"),
                  encoding="utf-8") as handle:
            text = handle.read()
        rows = [tuple(cell.strip() for cell in line.strip("|\n").split(" | "))
                for line in text.split("| Cause |", 1)[1].splitlines()[2:2 + len(stops.CAUSES) + 1]]
        self.assertEqual(rows[:-1], [("`%s`" % name, "yes" if avoidable else "no", when)
                                     for name, avoidable, when in stops.CAUSES])
        self.assertEqual(rows[-1], ("",), "the table has no other cause")


class SessionStopsTest(unittest.TestCase):
    def causes(self, record, turns, **more):
        found, waiting = stops.of_session(record, turns, MARKS, **more)
        return [stop["cause"] for stop in found], waiting

    def test_an_ask_in_the_terminal_is_a_stop_without_a_cause(self):
        merged = {"end": "merged", "at": stamp(300)}
        self.assertEqual(self.causes(merged, [(0, 100, ASK), (200, 310, "Merged.")]),
                         (["unknown"], False))
        self.assertEqual(self.causes(None, [(0, 100, "**FOR THE PERSON:** x")]), (["unknown"], True))

    def test_what_is_not_an_ask(self):
        turns = [(0, 100, "I wait for the CI."), (150, 200, "It says FOR THE PERSON: in the middle."),
                 (250, None, "")]
        self.assertEqual(self.causes(None, turns), ([], False))
        # What it says once merged asks for nothing that stopped it.
        self.assertEqual(self.causes({"end": "merged", "at": stamp(50)}, [(0, 100, ASK)]), ([], False))

    def test_a_finish_and_its_line_in_the_same_turn_are_one_stop(self):
        record = {"end": "needs-person", "at": stamp(90), "stops": [
            {"at": stamp(80), "cause": "tool"}, {"at": stamp(90), "cause": "reserved"}]}
        self.assertEqual(self.causes(record, [(0.5, 100, ASK)]), (["reserved"], True))

    def test_the_talk_with_the_person_is_one_stop(self):
        turns = [(0, 100, ASK), (150, 200, ASK), (250, 300, "Done."), (350, 400, ASK)]
        self.assertEqual(self.causes(None, turns), (["unknown"], True))
        record = {"end": "merged", "at": stamp(500), "stops": [{"at": stamp(180), "cause": "tool"}]}
        self.assertEqual(self.causes(record, turns), (["tool"], True))
        # It has a row already, with its stop.
        self.assertEqual(self.causes(None, turns, since=120), ([], True))

    def test_without_the_turns_only_what_finish_recorded(self):
        record = {"end": "merged", "at": stamp(300), "stops": [{"at": stamp(80), "cause": "ci"},
                                                             {"at": stamp(90), "cause": "nonsense"}, "broken"]}
        self.assertEqual(self.causes(record, None), (["ci", "unknown"], False))
        self.assertEqual(self.causes(record, None, since=85), (["unknown"], False))
        self.assertEqual(self.causes({"end": "needs-person", "at": stamp(5)}, None), (["unknown"], False))


class ClaudeTurnsTest(Folder):
    def entry(self, kind, second, content, **extra):
        message = {"content": content, "id": extra.pop("id", "m%d" % second)}
        if extra.pop("ended", False):
            message["stop_reason"] = "end_turn"
        return json.dumps(dict({"type": kind, "timestamp": "1970-01-01T00:00:%02d.500Z" % second,
                                "message": message}, **extra))

    def test_turns(self):
        human = {"origin": {"kind": "human"}}
        text = [{"type": "text", "text": ASK}]
        write(self.tmp / "claude" / "projects" / "-work" / "s-1.jsonl", "\n".join([
            json.dumps({"type": "system"}), "{half",
            self.entry("user", 1, "Resolve it", **human),
            self.entry("assistant", 2, [{"type": "tool_use", "name": "Bash", "input": {}}]),
            self.entry("assistant", 3, [{"type": "thinking", "thinking": "x"}], id="m", ended=True),
            self.entry("assistant", 4, text, id="m", ended=True),
            self.entry("user", 10, "a background command ended", origin={"kind": "task-notification"}),
            self.entry("assistant", 11, "Noted.", ended=True),
            self.entry("user", 20, "[itm autopilot] This session is cut in 20 min", **human),
            self.entry("assistant", 21, "Fine.", ended=True),
            self.entry("user", 30, "go on", **human)]) + "\n")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}):
            self.assertEqual(agents.ClaudeCode().turns("s-1"), [
                (1.5, 4.5, ASK), (10.5, 11.5, "Noted."), (20.5, 21.5, "Fine."),
                (30.5, None, "")])
            self.assertIsNone(agents.ClaudeCode().turns("s-9"))


class ReportTest(unittest.TestCase):
    def lines(self, rows, before=()):
        found = []
        stops.report(rows, before, 7, out=found.append)
        return found

    @staticmethod
    def row(end, *causes, **more):
        return dict({"end": end, "stops": [{"at": 1, "cause": cause} for cause in causes]}, **more)

    def test_by_cause_with_the_share_and_the_period_before(self):
        rows = [self.row("needs-person", "reserved"), self.row("merged", "reserved", "ci"), self.row("merged"),
                {"end": "needs-person", "reason": "too big, a reserved path"}]  # before the causes
        self.assertEqual(self.lines(rows, [self.row("needs-person", "decision"), self.row("merged")]), [
            "Stops for the person: 4, in 3 of 4 sessions, by cause:",
            "  2x reserved (avoidable from the issue)", "  1x ci", "  1x unknown",
            "  Avoidable from the issue: 2 of 4 sessions (50%), against 1 of 2 sessions (50%) in the 7 days before; "
            "unknown causes are not counted as avoidable: 1 now, 0 before."])

    def test_a_session_that_merged_after_its_stop_is_one(self):
        rows = [self.row("needs-person", "too-big", session_id="a"), self.row("merged", session_id="a")]
        self.assertEqual(self.lines(rows)[0], "Stops for the person: 1, in 1 of 1 session, by cause:")
        self.assertIn("1 of 1 session (100%), against no session in the 7 days before.", self.lines(rows)[-1])

    def test_none(self):
        self.assertEqual(self.lines([]), [])
        self.assertEqual(self.lines([self.row("merged")])[0], "Stops for the person: none in 1 session.")


class PassStopsTest(PassCase):
    launcher = "headless"

    def causes(self):
        return [(row["end"], [stop["cause"] for stop in row["stops"] or ()]) for row in self.history()]

    def merge_on_github(self):
        self.pull(12)
        self.fake.items[7]["state"] = "closed"

    def summary(self):
        lines = []
        autopilot_summary.summary(self.root, 7, out=lines.append)
        return lines

    def test_a_stop_keeps_its_cause(self):
        self.issue(7)
        self.agent_does(7, "needs:a choice")
        self.run_pass()
        self.finished(7)
        self.run_pass()
        self.assertEqual(self.causes(), [("needs-person", ["decision"])])
        self.assertIn("  1x decision (avoidable from the issue)", self.summary())

    def test_an_ask_in_the_terminal_that_merged_is_merged_and_a_stop(self):
        self.issue(7)
        self.agent_does(7, "merged:12")
        self.run_pass()
        self.finished(7)
        self.merge_on_github()
        started = self.record(7)["started"]
        with mock.patch.object(self.adapter, "turns",
                               return_value=[(started - 9, started - 5, ASK), (started - 2, None, "")]):
            self.run_pass()
        self.assertEqual(self.causes(), [("merged", ["unknown"])])
        lines = self.summary()
        self.assertIn("1 session ended, 1 merged, 0 needing a person", lines[0])
        self.assertIn("Stops for the person: 1, in 1 of 1 session, by cause:", lines)

    def test_one_the_pass_ended_is_its_own_cause(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.edit_record(7, started=int(time.time()) - 3 * 3600)
        self.run_pass()
        self.assertEqual(self.causes(), [("needs-person", ["session"])])

    def closed_and_kept(self):
        """The session stopped, the pass closed it and its window is open."""
        self.issue(7)
        self.agent_does(7, "needs:a choice")
        self.run_pass()
        self.finished(7)
        self.run_pass()
        self.edit_record(7, kept=int(time.time()))

    def finish_merged(self):
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            finish.finish(self.root, 7, merged=12)

    def assertMergedAfterItsStop(self):
        self.assertEqual(self.causes(), [("needs-person", ["decision"]), ("merged", [])])
        rows = self.history()
        self.assertEqual((rows[1]["pr"], rows[1]["tokens"], rows[1]["cost_usd"]), (12, 0, 0.0))
        lines = self.summary()
        self.assertIn("1 session ended, 1 merged, 0 needing a person, 0 resumed; cost reported USD 0.25", lines[0])
        self.assertIn("Stops for the person: 1, in 1 of 1 session, by cause:", lines)
        self.assertTrue(self.record(7)["released"])

    def test_answered_in_its_window_it_merged(self):
        self.closed_and_kept()
        self.finish_merged()
        self.merge_on_github()
        self.run_pass()
        self.run_pass()
        self.assertMergedAfterItsStop()

    def test_merged_by_itm_merge_before_it_could_finish(self):
        self.closed_and_kept()
        self.merge_on_github()
        merges.record(self.root, {"at": time.time(), "repo": "%s/demo" % OWNER, "pr": 12, "autopilot": "demo@7",
                                  "by": "itm"})
        self.run_pass()
        self.assertMergedAfterItsStop()

    def test_a_merge_that_cannot_be_checked_is_tried_once_more(self):
        self.closed_and_kept()
        self.finish_merged()
        self.fake.items[7]["state"] = "closed"
        self.pull(12, merged=False)
        self.run_pass()
        self.assertFalse(self.record(7).get("released"))
        self.run_pass()
        self.assertTrue(self.record(7)["released"])
        self.assertEqual(self.causes(), [("needs-person", ["decision"])])

    def test_closed_by_the_person_without_a_merge_it_stays_a_stop(self):
        self.closed_and_kept()
        self.fake.items[7]["state"] = "closed"
        self.run_pass()
        self.assertEqual(self.causes(), [("needs-person", ["decision"])])


if __name__ == "__main__":
    unittest.main()
