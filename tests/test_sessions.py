"""`itm sessions watch`: the screen patterns of Claude Code (the spinner while
it thinks, the permission dialog only as a dialog, the line for the person
and when it was answered, commands and subagents in the background), idle
confirmed in two reads, one line per change only, and end to end with a fake
launcher whose read template returns fixed screens: the seven states, and
nothing of the screen in the output. The end of a session: itm sessions
finish checks the pull request and the journal entry before recording it, and
the watch reports it finished only idle, after checking the pull request
again, closes its tab with the close template, says what is left and ends
with the last one."""
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import agents, launchers
from issue_to_merge.base import ItmError
from issue_to_merge.commands import sessions
from tests.fakegithub import OWNER, GitHubCase
from tests.gitfixtures import needs_git
from tests.helpers import SRC, run_itm, write

# A text that is only on the screens: it must never come out.
MARK = "SCREEN-MARK-7f3a"

PERMISSION = "Bash command\n  curl https://example.invalid\nDo you want to proceed?\n> 1. Yes\n" + MARK
WORKING = "* Thinking... (12s - 1.2k tokens - esc to interrupt)\n" + MARK
IDLE = "> \n  ? for shortcuts\n" + MARK
OWN = "> \n  ? for shortcuts \u00b7 2 shells still running\n" + MARK
PERSON = "\u25cf The pull request is open.\n  FOR THE PERSON: merge " + MARK + "\n\u276f \n  ? for shortcuts\n"
FOOTER = "\n\u2500\u2500\u2500\n\u276f \n\u2500\u2500\u2500\n  ? for shortcuts\n"

CLAUDE = agents.ClaudeCode({})


def state(text, marks=(agents.PERSON_MARK,)):
    return CLAUDE.watch(text, marks)


class ClaudeScreenTest(unittest.TestCase):
    def test_states(self):
        self.assertEqual(state(PERMISSION), agents.WATCH_PERMISSION)
        self.assertEqual(state("Esc to cancel"), agents.WATCH_PERMISSION)
        self.assertEqual(state(WORKING), agents.WATCH_WORKING)
        self.assertEqual(state("x\nctrl+b to run in background"), agents.WATCH_WORKING)
        self.assertEqual(state("ESC TO INTERRUPT"), agents.WATCH_WORKING)
        self.assertEqual(state(IDLE), agents.WATCH_IDLE)
        self.assertEqual(state(OWN), agents.WATCH_OWN)
        self.assertEqual(state(PERSON), agents.WATCH_PERSON)

    def test_background(self):
        for text in ("> \n  \u00b7 1 shell\n", "> \n  1 shell still running", "> \n  done \u00b7 2 monitors still running",
                     "> \n  auto mode on \u00b7 1 monitor",
                     "\u273b Crunched for 1s \u00b7 done 5:01 AM \u00b7 1 monitor" + FOOTER):
            self.assertEqual(state(text), agents.WATCH_OWN, text)
        for text in ("> \n  the bash shells", "> \n  the monitor of the box"):
            self.assertEqual(state(text), agents.WATCH_IDLE, text)
        self.assertEqual(state(WORKING + "\n\u00b7 1 shell"), agents.WATCH_WORKING)
        self.assertEqual(state(OWN + "\nDo you want to proceed?"), agents.WATCH_PERMISSION)

    def test_subagents(self):
        waiting = ("\u273b Waiting for 2 background agents to finish" + FOOTER
                   + "  \u25ef reviewer  Review the diff  21s \u00b7 \u2193 114.8k tokens\n")
        self.assertEqual(state(waiting), agents.WATCH_OWN)
        self.assertEqual(state("\u273b Waiting for 1 background agent to finish" + FOOTER), agents.WATCH_OWN)
        self.assertEqual(state(FOOTER + "  \u25ef reader  Read the output  1m 4s \u00b7 \u2193 12k tokens\n"),
                         agents.WATCH_OWN)
        self.assertEqual(state(waiting + "Do you want to proceed?"), agents.WATCH_PERMISSION)
        self.assertEqual(state("> \n  the background agents of the folder" + FOOTER), agents.WATCH_IDLE)

    def test_spinner(self):
        for spinner in ("\u2736 Razzmatazzing\u2026 (thinking with medium effort)",
                        "\u273b Razzmatazzing\u2026 (21m 19s \u00b7 thought for 8s)",
                        "\u00b7 Razzmatazzing\u2026 (21m 24s \u00b7 thought for 1s)",
                        "\u2722 Wibbling\u2026 (5m 33s \u00b7 thinking)",
                        "* Razzmatazzing\u2026 (26s \u00b7 \u2193 1.4k tokens)",
                        "\u2733 Running the suite\u2026 (2m 3s \u00b7 thinking)"):
            self.assertEqual(state("\u25cf Running 1 shell command\u2026\n" + spinner + FOOTER), agents.WATCH_WORKING,
                             spinner)
        self.assertEqual(state("\u273b Worked for 34m 19s \u00b7 done 4:53 AM" + FOOTER), agents.WATCH_IDLE)
        self.assertEqual(state("\u25cf Running 1 shell command\u2026" + FOOTER), agents.WATCH_IDLE)
        self.assertEqual(state("* a list that goes on\u2026" + FOOTER), agents.WATCH_IDLE)
        self.assertEqual(state("\u2736 Thinking\u2026 (thinking)\nDo you want to proceed?" + FOOTER),
                         agents.WATCH_PERMISSION)

    def test_permission_only_in_the_dialog(self):
        dialog = (" Do you want to proceed?\n \u276f 1. Yes\n   2. No, and tell Claude what to do differently (esc)\n\n"
                  " Esc to cancel \u00b7 Tab to amend\n")
        self.assertEqual(state("\u25cf Bash(ls)\n" + dialog), agents.WATCH_PERMISSION)
        self.assertEqual(state("\u2502 Do you want to proceed? \u2502\n\u2502 \u276f 1. Yes \u2502"), agents.WATCH_PERMISSION)
        in_a_diff = ("\u25cf Update(tests/test_x.py)\n"
                     "      124 +    check(\"x\\nDo you want to proceed?\")\n"
                     "      125 +    check(\"Esc to cancel\")\n"
                     "  \u23bf  Allowed by auto mode\n")
        self.assertEqual(state(in_a_diff + IDLE), agents.WATCH_IDLE)
        self.assertEqual(state(in_a_diff + "\u2736 Thinking\u2026 (3s \u00b7 thinking)" + FOOTER), agents.WATCH_WORKING)

    def test_the_line_for_the_person(self):
        line = "\u25cf The plan.\n  FOR THE PERSON: go ahead with the plan\n"
        self.assertEqual(state(line + FOOTER), agents.WATCH_PERSON)
        self.assertEqual(state(PERSON + "  \u00b7 1 shell\n"), agents.WATCH_PERSON,
                         "it wins over the shells: the wait for the merge runs in the background")
        self.assertEqual(state("\u25cf FOR THE PERSON: merge\n" + FOOTER), agents.WATCH_PERSON,
                         "the bullet of its own line does not answer it")
        self.assertEqual(state(PERSON + WORKING), agents.WATCH_WORKING)
        self.assertEqual(state(PERSON + "Do you want to proceed?"), agents.WATCH_PERMISSION)
        self.assertEqual(state("  it says FOR THE PERSON: something\n> \n"), agents.WATCH_IDLE,
                         "inside a sentence it does not count")
        self.assertEqual(state("  for the person: something\n> \n"), agents.WATCH_IDLE)
        self.assertEqual(state(line + "\n\u276f \n" + FOOTER), agents.WATCH_PERSON, "the empty prompt is no answer")
        self.assertEqual(state(line + "\u25cf Done.\n  FOR THE PERSON: merge\n" + FOOTER), agents.WATCH_PERSON,
                         "the last line counts")

    def test_answered_is_not_waiting(self):
        line = "\u25cf The plan.\n  FOR THE PERSON: go ahead with the plan\n"
        self.assertEqual(state(line + "\n\u276f go ahead\n" + FOOTER), agents.WATCH_IDLE,
                         "a prompt line with text answers it")
        self.assertEqual(state(line + "\n\u276f go ahead\n\n\u25cf Waiting for the CI.\n"
                               + FOOTER.replace("shortcuts\n", "shortcuts \u00b7 1 shell still running\n")),
                         agents.WATCH_OWN, "answered and the session went on: the rest decides")
        self.assertEqual(state(line + "\u25cf I went on without it.\n" + FOOTER), agents.WATCH_IDLE,
                         "a new message of the session answers it")

    def test_own_mark(self):
        line = "\u25cf El plan.\n  PARA LA PERSONA: dale al plan\n" + FOOTER
        self.assertEqual(state(line), agents.WATCH_IDLE, "without the mark configured it is not the line")
        marks = agents.person_marks({"ITM_PERSON_MARK": " PARA LA PERSONA: "})
        self.assertEqual(marks, (agents.PERSON_MARK, "PARA LA PERSONA:"))
        self.assertEqual(state(line, marks), agents.WATCH_PERSON)
        self.assertEqual(state(PERSON, marks), agents.WATCH_PERSON, "the base line still counts")
        self.assertEqual(agents.person_marks({}), (agents.PERSON_MARK,))
        with self.assertRaises(ItmError):
            agents.person_marks({"ITM_PERSON_MARK": "A:\nB:"})

    def test_an_agent_without_patterns(self):
        self.assertIsNone(agents.Adapter({}).watch(IDLE))
        self.assertFalse(agents.Adapter.watches)
        self.assertTrue(agents.ClaudeCode.watches)


class WatcherTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(sessions.parse(["a=1", "b-2.x=term:9"]), {"a": "1", "b-2.x": "term:9"})
        for bad in (["a"], ["=h"], ["a="], ["a=1", "a=2"], ["a b=1"], ["a;rm=1"], ["a=-x"]):
            with self.assertRaises(ItmError, msg=repr(bad)):
                sessions.parse(bad)

    def test_idle_needs_two_reads_and_a_repeated_state_prints_nothing(self):
        reads = iter(["idle", "idle", "working", "working", "idle", "working", "idle", "idle"])
        watcher = sessions.Watcher({"a": "h"})
        out = [watcher.round(lambda title, handle: next(reads)) for _ in range(8)]
        self.assertEqual(out, [[], [("a", "idle")], [("a", "working")], [], [], [], [], [("a", "idle")]])

    def test_a_broken_read_is_a_read_error_and_does_not_stop(self):
        def broken(title, handle):
            raise RuntimeError(MARK)
        self.assertEqual(sessions.Watcher({"a": "h"}).round(broken), [("a", sessions.READ_ERROR)])
        self.assertEqual(sessions.Watcher({"a": "h"}).round(lambda t, h: MARK), [("a", sessions.READ_ERROR)],
                         "a state that is not one of the states is never printed")

    def test_rounds_and_interval(self):
        lines, naps = [], []
        sessions.watch({"a": "h"}, lambda t, h: "working", 7, rounds=3, write=lines.append, sleep=naps.append,
                       clock=lambda: "12:00:00")
        self.assertEqual(lines, ["12:00:00 a: working"])
        self.assertEqual(naps, [7, 7])


    def test_a_session_that_finished_is_reported_only_idle_and_leaves_the_watch(self):
        screens = {"a": iter(["working", "idle", "idle"]), "b": iter(["working"] * 3)}
        asked = []

        def finish(title, handle):
            asked.append(title)
            return (True, "pull request o/r#1 merged; tab closed") if title == "a" else None
        lines, naps = [], []
        code = sessions.watch({"a": "h1", "b": "h2"}, lambda t, h: next(screens[t]), 5, rounds=3,
                              write=lines.append, sleep=naps.append, clock=lambda: "12:00:00", finish=finish)
        self.assertEqual(code, 0)
        self.assertEqual(asked, ["a"], "only a session confirmed idle is asked whether it finished")
        self.assertEqual(lines, ["12:00:00 a: working", "12:00:00 b: working", "12:00:00 a: finished",
                                 "12:00:00 a: pull request o/r#1 merged; tab closed",
                                 "12:00:00 still watched: b (working)"])

    def test_the_watch_ends_when_none_is_left(self):
        lines, naps = [], []
        code = sessions.watch({"a": "h"}, lambda t, h: "idle", 5, rounds=4, write=lines.append, sleep=naps.append,
                              clock=lambda: "12:00:00", finish=lambda t, h: (True, ""))
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["12:00:00 a: finished", "12:00:00 none left: every session finished"])
        self.assertEqual(naps, [5])

    def test_an_end_not_verified_stays_idle_and_is_said_once_per_reason(self):
        reasons = iter([None, "the pull request o/r#1 is still open", "the pull request o/r#1 is still open",
                        "boom"])

        def finish(title, handle):
            reason = next(reasons)
            if reason == "boom":
                raise RuntimeError(MARK)
            return None if reason is None else (False, reason)
        watcher = sessions.Watcher({"a": "h"}, finish)
        out = [watcher.round(lambda t, h: "idle") for _ in range(5)]
        self.assertEqual(out, [[], [("a", "idle")],
                               [("a", "finish not verified: the pull request o/r#1 is still open")], [],
                               [("a", "finish not verified: the check failed")]])
        self.assertEqual(watcher.sessions, {"a": "h"})
        self.assertEqual(watcher.left(), "still watched: a (idle)")


# The fake terminal application: `alive <state> <handle>` exits 1 for the
# handle "gone"; `show <state> <handle>` exits 0 and answers JSON with
# "connected": false for it (as Orca does); `read <state> <handle>` exits 3 for "broken", sleeps for
# "hangs" (then writes an idle screen, so a read that is not cut is not a
# read error), and otherwise writes the next screen of <handle> (the last one
# again once they run out), counting the reads in <state>/<handle>.n.
FAKE_TERMINAL = r'''
import json, os, sys, time
action, state, handle = sys.argv[1:4]
if action == "alive":
    sys.exit(1 if handle == "gone" else 0)
if action == "close":
    open(os.path.join(state, handle + ".closed"), "w").close()
    sys.exit(4 if handle == "stuck" else 0)
if action == "show":
    print(json.dumps({"result": {"terminal": {"connected": handle != "gone"}}}))
    sys.exit(0)
if handle == "broken":
    sys.exit(3)
if handle == "hangs":
    time.sleep(20)
    sys.stdout.write("> \n  ? for shortcuts\n")
    sys.exit(0)
counter = os.path.join(state, handle + ".n")
n = int(open(counter).read()) if os.path.exists(counter) else 0
screens = sorted(name for name in os.listdir(state) if name.startswith(handle + ".") and not name.endswith(".n"))
if not screens:
    sys.exit(1)
with open(os.path.join(state, screens[min(n, len(screens) - 1)]), "rb") as source:
    sys.stdout.buffer.write(source.read())
with open(counter + ".tmp", "w") as out:
    out.write(str(n + 1))
os.replace(counter + ".tmp", counter)
'''

SEQUENCES = {
    "h1": [WORKING, IDLE, IDLE, PERMISSION],
    "h2": [PERSON, PERSON, OWN, OWN],
}


class WatchCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-sessions-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.state = self.tmp / "terminal-state"
        self.state.mkdir()
        write(self.tmp / "terminal.py", FAKE_TERMINAL)
        for handle, screens in SEQUENCES.items():
            for i, text in enumerate(screens):
                write(self.state / ("%s.%d" % (handle, i)), text)

    def configure(self, alive=True, read=True, extra="", close=False):
        base = [sys.executable, str(self.tmp / "terminal.py")]
        lines = ["ITM_AGENT=claude"]
        if close:
            lines.append("ITM_AUTOPILOT_COMMAND_CLOSE=%s" % json.dumps(base + ["close", str(self.state), "{handle}"]))
        if alive:
            action = alive if isinstance(alive, str) else "alive"
            lines.append("ITM_AUTOPILOT_COMMAND_ALIVE=%s" % json.dumps(base + [action, str(self.state), "{handle}"]))
        if read:
            lines.append("ITM_AUTOPILOT_COMMAND_READ=%s" % json.dumps(base + ["read", str(self.state), "{handle}"]))
        write(self.tmp / "itm.env", "\n".join(lines) + "\n" + extra)

    def watch(self, *args):
        return run_itm("sessions", "watch", *args, cwd=str(self.tmp))

    def test_the_seven_states_one_line_per_change(self):
        self.configure()
        code, out, err = self.watch("one=h1", "two=h2", "three=gone", "four=broken", "--interval", "1",
                                    "--rounds", "4")
        self.assertEqual(code, 0, err)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual([line.split(" ", 1)[1] for line in lines],
                         ["one: working", "two: waits for the person", "three: no terminal", "four: read error",
                          "one: idle", "two: waiting on something of its own", "one: asks for a permission"])
        for line in lines:
            self.assertRegex(line.split(" ", 1)[0], r"^\d\d:\d\d:\d\d$")
        self.assertNotIn(MARK, out)
        self.assertNotIn(MARK, err)

    def test_each_line_reaches_a_pipe_before_the_watch_ends(self):
        # The watch does not end by itself: a line that waits in a buffer is
        # never seen by whoever reads the pipe (a monitor in the background).
        self.configure()
        env = dict(os.environ, PYTHONPATH=SRC + (os.pathsep + os.environ["PYTHONPATH"]
                                                 if os.environ.get("PYTHONPATH") else ""))
        env.pop("PYTHONUNBUFFERED", None)
        proc = subprocess.Popen([sys.executable, "-m", "issue_to_merge", "sessions", "watch", "one=h1",
                                 "--interval", "1"],
                                cwd=str(self.tmp), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.kill)
        lines = queue.Queue()
        threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
        try:
            first = lines.get(timeout=30)
        except queue.Empty:
            self.fail("the first line did not reach the pipe while the watch was running")
        self.assertIsNone(proc.poll(), "the watch ended: the line came with its end, not on time")
        self.assertRegex(first.decode("utf-8"), r"^\d\d:\d\d:\d\d one: working\r?\n$")

    def test_the_alive_key_of_a_json_answer(self):
        self.configure(alive="show", extra="ITM_AUTOPILOT_COMMAND_ALIVE_KEY=result.terminal.connected\n")
        code, out, err = self.watch("one=h1", "three=gone", "--rounds", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual([line.split(" ", 1)[1] for line in out.splitlines() if line.strip()],
                         ["one: working", "three: no terminal"])

    def test_without_alive_a_failed_read_is_no_terminal(self):
        self.configure(alive=False)
        code, out, err = self.watch("four=broken", "--rounds", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual([line.split(" ", 1)[1] for line in out.splitlines() if line.strip()], ["four: no terminal"])

    def test_a_read_that_hangs_is_a_read_error(self):
        self.configure()
        found = launchers.templates(self.tmp, required=())
        read = sessions.reader(self.tmp, found, CLAUDE, (agents.PERSON_MARK,))
        with mock.patch.object(launchers, "READ_TIMEOUT", 1):
            self.assertEqual(read("five", "hangs"), sessions.READ_ERROR)

    def test_the_own_mark_from_the_configuration(self):
        write(self.state / "h3.0", "\u25cf El plan.\n  PARA LA PERSONA: " + MARK + "\n" + FOOTER)
        self.configure(extra="ITM_PERSON_MARK=PARA LA PERSONA:\n")
        code, out, err = self.watch("one=h3", "--rounds", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual([line.split(" ", 1)[1] for line in out.splitlines() if line.strip()],
                         ["one: waits for the person"])
        self.assertNotIn(MARK, out)

    def record(self, title, number=7):
        write(sessions.record_path(self.tmp, title),
              json.dumps({"title": title, "owner": "o", "repo": "r", "pull_request": number, "state": "merged",
                          "journal": "requests/x.md", "at": "2026-12-12T00:00:00Z"}))

    def run_watch(self, sessions_given, pulls, rounds=6, close=True):
        self.configure(close=close)
        found = launchers.templates(self.tmp, required=())
        gh = mock.Mock()
        gh.get.side_effect = lambda path: pulls[path]
        lines = []
        code = sessions.watch(sessions_given, sessions.reader(self.tmp, found, CLAUDE, (agents.PERSON_MARK,)), 0,
                              rounds=rounds, write=lines.append, sleep=lambda s: None, clock=lambda: "t",
                              finish=sessions.finisher(self.tmp, found, lambda: gh))
        return code, lines, gh

    def test_a_finished_session_has_its_tab_closed_and_the_watch_ends(self):
        write(self.state / "h4.0", WORKING)
        write(self.state / "h4.1", IDLE)
        self.record("one")
        code, lines, gh = self.run_watch({"one": "h4", "two": "h1"},
                                         {"repos/o/r/pulls/7": {"merged": True, "state": "closed"}})
        self.assertEqual(code, 0)
        self.assertIn("t one: finished", lines)
        self.assertIn("t one: pull request o/r#7 merged; tab closed", lines)
        self.assertIn("t still watched: two (idle)", lines)
        self.assertTrue((self.state / "h4.closed").exists(), "the close template closed its tab")
        self.assertFalse((self.state / "h1.closed").exists())
        self.assertFalse(sessions.record_path(self.tmp, "one").exists(), "the end is used once")
        self.assertNotIn("t one: idle", lines, "a finished session is reported finished, not idle")
        self.assertNotIn(MARK, "\n".join(lines))

    def test_without_the_close_template_or_when_it_fails_it_says_to_close_it_by_hand(self):
        write(self.state / "stuck.0", IDLE)
        self.record("one")
        code, lines, _ = self.run_watch({"one": "stuck"}, {"repos/o/r/pulls/7": {"merged": False, "state": "closed"}})
        self.assertEqual(lines, ["t one: finished",
                                 "t one: pull request o/r#7 closed; its tab was not closed "
                                 "(ITM_AUTOPILOT_COMMAND_CLOSE exited with 4): close it by hand",
                                 "t none left: every session finished"])
        self.record("one")
        code, lines, _ = self.run_watch({"one": "stuck"},
                                        {"repos/o/r/pulls/7": {"merged": True}}, close=False)
        self.assertIn("t one: pull request o/r#7 merged; ITM_AUTOPILOT_COMMAND_CLOSE is not set: close its tab by hand",
                      lines)

    def test_an_open_pull_request_is_not_finished(self):
        write(self.state / "idle.0", IDLE)
        self.record("one")
        code, lines, _ = self.run_watch({"one": "idle"}, {"repos/o/r/pulls/7": {"merged": False, "state": "open"}},
                                        rounds=4)
        self.assertEqual(lines, ["t one: idle", "t one: finish not verified: the pull request o/r#7 is still open"])
        self.assertFalse((self.state / "idle.closed").exists())
        self.assertTrue(sessions.record_path(self.tmp, "one").exists())
        for record in ({"title": "other", "owner": "o", "repo": "r", "pull_request": 7},
                       {"title": "one", "owner": "o", "repo": "r", "pull_request": True},
                       {"title": "one", "owner": "o/x", "repo": "r", "pull_request": 7}, ["one"]):
            write(sessions.record_path(self.tmp, "one"), json.dumps(record))
            code, lines, _ = self.run_watch({"one": "idle"}, {}, rounds=3)
            self.assertEqual(lines, ["t one: idle", "t one: finish not verified: its recorded end is not valid"],
                             record)
        write(sessions.record_path(self.tmp, "one"), "{")
        code, lines, _ = self.run_watch({"one": "idle"}, {}, rounds=3)
        self.assertIn("t one: finish not verified: its recorded end could not be read", lines)

    def test_without_the_read_template_it_says_which_setting(self):
        self.configure(read=False)
        code, out, err = self.watch("one=h1", "--rounds", "1")
        self.assertEqual(code, 1)
        self.assertIn("ITM_AUTOPILOT_COMMAND_READ is missing", err)
        self.assertEqual(out, "")

    def test_bad_arguments(self):
        self.configure()
        code, _, err = self.watch("one", "--rounds", "1")
        self.assertEqual(code, 1)
        self.assertIn("<title>=<handle>", err)
        code, _, err = self.watch("one=h1", "--interval", "0")
        self.assertEqual(code, 1)
        self.assertIn("--interval", err)
        code, _, err = self.watch("one=h1", "--agent", "other", "--rounds", "1")
        self.assertEqual(code, 1)
        self.assertIn("no screen patterns for the agent 'other'", err)

    def test_outside_a_work_folder(self):
        code, _, err = self.watch("one=h1", "--rounds", "1")
        self.assertEqual(code, 1)
        self.assertIn("not a work folder", err)


@needs_git
class FinishTest(GitHubCase):
    """itm sessions finish: the pull request merged or closed on GitHub and
    the journal entry committed and pushed, or nothing is recorded."""

    PULL = "/repos/%s/demo/pulls/12" % OWNER

    def git(self, *args):
        done = subprocess.run(["git", "-c", "user.name=Dev", "-c", "user.email=dev@example.invalid",
                               "-c", "commit.gpgsign=false"] + list(args),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def setUp(self):
        super().setUp()
        self.journal = self.root / "journal"
        self.remote = self.tmp / "journal.git"
        self.git("init", "-q", "--bare", str(self.remote))
        self.git("init", "-q", str(self.journal))
        self.git("-C", str(self.journal), "symbolic-ref", "HEAD", "refs/heads/main")
        write(self.journal / "requests" / "a.md", "a\n")
        self.git("-C", str(self.journal), "add", "-A")
        self.git("-C", str(self.journal), "commit", "-q", "-m", "journal: a")
        self.git("-C", str(self.journal), "remote", "add", "origin", str(self.remote))
        self.git("-C", str(self.journal), "push", "-q", "origin", "main:refs/heads/main")
        self.git("-C", str(self.journal), "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        self.routes[("GET", self.PULL)] = (200, {"merged": True, "state": "closed"})

    def finish(self, *extra, pull="demo#12", journal="journal/requests/a.md"):
        return self.itm("sessions", "finish", "one", "--pull-request", pull, "--journal", journal, *extra)

    def test_merged_and_recorded(self):
        code, out, err = self.finish()
        self.assertEqual(code, 0, err)
        self.assertIn("Recorded: one finished", out)
        record = json.loads(sessions.record_path(self.root, "one").read_text(encoding="utf-8"))
        self.assertEqual({k: record[k] for k in ("title", "owner", "repo", "pull_request", "state", "journal")},
                         {"title": "one", "owner": OWNER, "repo": "demo", "pull_request": 12, "state": "merged",
                          "journal": "requests/a.md"})
        self.assertNoWrites()
        self.routes[("GET", self.PULL)] = (200, {"merged": False, "state": "closed"})
        self.assertEqual(self.finish(journal="requests/a.md")[0], 0)
        self.assertEqual(sessions.read_record(self.root, "one")["state"], "closed")

    def test_an_open_pull_request_is_refused(self):
        self.routes[("GET", self.PULL)] = (200, {"merged": False, "state": "open"})
        code, _, err = self.finish()
        self.assertEqual(code, 1)
        self.assertIn("is still open", err)
        self.assertFalse(sessions.record_path(self.root, "one").exists())

    def test_the_journal_entry_has_to_be_committed_and_pushed(self):
        write(self.journal / "requests" / "b.md", "b\n")
        code, _, err = self.finish(journal="requests/b.md")
        self.assertEqual(code, 1)
        self.assertIn("not committed", err)
        write(self.journal / "requests" / "a.md", "a2\n")
        code, _, err = self.finish()
        self.assertEqual(code, 1)
        self.assertIn("changes not committed", err)
        self.git("-C", str(self.journal), "commit", "-q", "-am", "journal: a2")
        code, _, err = self.finish()
        self.assertEqual(code, 1)
        self.assertIn("not pushed", err)
        self.git("-C", str(self.journal), "push", "-q", "origin", "main:refs/heads/main")
        self.git("-C", str(self.journal), "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        self.assertEqual(self.finish()[0], 0)
        code, _, err = self.finish(journal="../itm.env")
        self.assertEqual(code, 1)
        self.assertIn("not inside the journal", err)
        self.assertFalse((self.root / ".itm" / "sessions" / "finished" / "two.json").exists())

    def test_bad_arguments_and_an_autopilot_session(self):
        for pull in ("demo", "demo#x", "demo#0", "a/b/c#1", "#3"):
            code, _, err = self.finish(pull=pull)
            self.assertEqual(code, 1, pull)
        code, _, err = self.itm("sessions", "finish", "a b", "--pull-request", "demo#12", "--journal", "requests/a.md")
        self.assertEqual(code, 1)
        self.assertIn("can only have letters", err)
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@12"}):
            code, _, err = self.finish()
        self.assertEqual(code, 1)
        self.assertIn("itm autopilot finish", err)
        self.assertFalse(sessions.record_path(self.root, "one").exists())


if __name__ == "__main__":
    unittest.main()
