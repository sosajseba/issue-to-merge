"""The pass of the autopilot (`itm autopilot pass`), with the fake GitHub, a
fake agent (a Python script that behaves like an agent: it starts, runs
`itm autopilot finish`, goes quiet or dies) and the headless launcher, on
the three systems. Also pause, resume, stop, plan, summary, the line of
`itm doctor` and `itm merge` in mode pr. No real agent is ever launched."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import agents, finish, images, launchers, processes
from issue_to_merge.autopilot import candidates, reserved, rounds, settings as autopilot_settings
from issue_to_merge.autopilot import status as autopilot_status
from issue_to_merge.autopilot import summary as autopilot_summary
from issue_to_merge.base import ItmError
from issue_to_merge.commands import merge as merge_command

from .fakegithub import BASE, FAKE_SECRET, OWNER, REPO
from .helpers import SRC, write
from .test_autopilot import APPROVER, AutopilotCase
from .test_launchers import calls, command_launcher

# The fake agent. What it does on each start is in plan.json, by issue:
# {"7": ["merged:12", "die"]} merges on the first start and dies on the
# second. It writes down each start and its arguments, and a Ctrl+C ends it.
FAKE_AGENT = r'''
import json, os, signal, subprocess, sys, time
out = os.environ["FAKE_OUT"]
repo, number = os.environ["ITM_AUTOPILOT_SESSION"].split("@")

def interrupted(signum, frame):
    open(os.path.join(out, number + ".interrupted"), "w").close()
    sys.exit(0)

for name in ("SIGINT", "SIGBREAK"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), interrupted)
count = os.path.join(out, number + ".count")
start = int(open(count).read()) if os.path.exists(count) else 0
with open(count, "w") as handle:
    handle.write(str(start + 1))
with open(os.path.join(out, "plan.json")) as handle:
    steps = json.load(handle)[number]
step = steps[min(start, len(steps) - 1)]
# Written aside and renamed: the test waits for the file to exist and reads it
# at once, and on Windows it could see it created but still empty.
started = os.path.join(out, "%s.started-%d" % (number, start))
with open(started + ".tmp", "w") as handle:
    json.dump({"argv": sys.argv[1:], "cwd": os.getcwd()}, handle)
os.replace(started + ".tmp", started)
itm = [sys.executable, "-m", "issue_to_merge", "autopilot", "finish", number]
if step == "die":
    sys.exit(3)
if step.startswith("merged:"):
    subprocess.run(itm + ["--merged", step.split(":", 1)[1]], check=True)
elif step.startswith("needs:"):
    subprocess.run(itm + ["--needs-person", step.split(":", 1)[1], "--cause", "decision"], check=True)
elif step == "idle":
    open(os.path.join(out, sys.argv[1] + ".turn"), "w").close()
for _ in range(1200):
    time.sleep(0.1)
'''


def wait_for(check, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return check()


class FakeAdapter(agents.Adapter):
    name = "fake"
    denials = agents.REQUIRED_DENIALS
    models = {"small": "fake-small", "medium": "fake-medium", "large": "fake-large"}

    def __init__(self, script, out):
        super().__init__(None)
        self.script, self.out = script, out
        self.allowed = None
        self.prompts = []

    def command(self, root, session_id, prompt, model, effort, resume=False):
        self.prompts.append(prompt)
        return [sys.executable, str(self.script), session_id, model, effort] + (["--resume"] if resume else [])

    def prepare(self, root):
        pass

    def cost(self, session_id):
        return {"cost_usd": 0.25, "tokens": 1000}

    CATCH_UP = {"sync_main": 2, "minutes": 12.0, "tokens": 300, "session_minutes": 40.0, "session_tokens": 1000}

    def catch_up(self, session_id):
        return dict(self.CATCH_UP)

    def budget(self, state_dir=None):
        return self.allowed

    def activity(self, session_id):
        turn = self.out / (session_id + ".turn")
        if not turn.is_file():
            return False, time.time()
        return True, turn.stat().st_mtime

    def environment(self):
        return {"FAKE_OUT": str(self.out), "PYTHONPATH": SRC}


class OtherAdapter(FakeAdapter):
    """Another agent, configured after a session was launched."""
    name = "other"


class PassCase(AutopilotCase):
    ROW = "demo\t%s\tmerge\t2\n" % APPROVER

    def run(self, result=None):
        """A test that fails or errs carries what its passes printed (their
        warnings say why a session was not closed, kept or released): the
        passes run quiet, and without it the log only shows the assertion."""
        if result is None:
            return super().run(result)
        before = [(entries, len(entries)) for entries in (result.failures, result.errors)]
        outcome = super().run(result)
        passes = getattr(self, "pass_output", None)
        if passes:
            text = "".join("\n--- pass %d ---\n%s" % (n, out or "(nothing)\n") for n, out in enumerate(passes, 1))
            for entries, start in before:
                for index in range(start, len(entries)):  # only this test's: it ran alone
                    test, trace = entries[index]
                    entries[index] = (test, trace + "\nWhat the passes of the test printed:" + text)
        return outcome

    def setUp(self):
        super().setUp()
        self.pass_output = []
        self.out = self.tmp / "out"
        self.out.mkdir()
        self.script = self.tmp / "agent.py"
        write(self.script, FAKE_AGENT)
        self.adapter = FakeAdapter(self.script, self.out)
        self.plan = {}
        self.comments, self.pulls, self.events = [], {}, []
        self.routes[("GET", BASE)] = lambda r: (200, {"full_name": "%s/%s" % (OWNER, REPO), "private": True,
                                                      "default_branch": "main"})
        self.addCleanup(self.cut_everything)
        patcher = mock.patch.object(rounds, "agent_of", lambda cfg: self.adapter)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cut_everything(self):
        folder = launchers.sessions_dir(self.root)
        for path in folder.glob("*/session.json") if folder.is_dir() else []:
            session = json.loads(path.read_text(encoding="utf-8"))
            if launchers.alive(session):
                processes.kill_tree(session["pid"])

    # -- the fake GitHub, writable

    def issue(self, number, **options):
        item = self.fake.issue(number, **options)
        self.writable(number)
        return item

    def writable(self, number):
        base = "%s/issues/%d" % (BASE, number)
        item = lambda: self.fake.items[number]  # noqa: E731

        def add(request):
            self.events.append(("add", number, request.json()["labels"]))
            for name in request.json()["labels"]:
                if name not in [label["name"] for label in item()["labels"]]:
                    item()["labels"].append({"name": name})
                    self.fake.labeled(number, name, APPROVER, self.fake.tick())
            return 200, item()["labels"]

        def remove(name):
            def answer(request):
                self.events.append(("remove", number, name))
                before = len(item()["labels"])
                item()["labels"] = [label for label in item()["labels"] if label["name"] != name]
                if len(item()["labels"]) < before:
                    self.fake.events.setdefault(number, []).append(
                        {"event": "unlabeled", "label": {"name": name}, "actor": {"login": APPROVER},
                         "created_at": self.fake.tick()})
                return (200, item()["labels"]) if len(item()["labels"]) < before else (404, {"message": "Not Found"})
            return answer

        def comment(request):
            body = request.json()["body"]
            # The markers of the owner apart: the tests look at the other comments.
            if candidates.MARKER.split("%s")[0] not in body:
                self.comments.append((number, body))
            self.fake.comments.setdefault(number, []).append(
                {"user": {"login": APPROVER}, "created_at": self.fake.tick(), "body": body})
            self.posted = getattr(self, "posted", 0) + 1
            index = self.posted
            self.routes[("GET", "%s/issues/comments/%d" % (BASE, index))] = lambda r: (200, {"body": body})
            return 201, {"id": index, "html_url": "https://example.invalid/c/%d" % index}

        self.routes[("POST", base + "/labels")] = add
        for role in autopilot_settings.LABEL_ROLES:
            self.routes[("DELETE", "%s/labels/%s" % (base, role))] = remove(role)
        self.routes[("POST", base + "/comments")] = comment

    def pull(self, number, merged=True, base="main"):
        self.routes[("GET", "%s/pulls/%d" % (BASE, number))] = lambda r: (200, {
            "number": number, "merged": merged, "base": {"ref": base}})

    def labels(self, number):
        return sorted(label["name"] for label in self.fake.items[number]["labels"])

    # -- the agent and the pass

    def agent_does(self, number, *steps):
        self.plan[str(number)] = list(steps)
        write(self.out / "plan.json", json.dumps(self.plan))

    launcher = "headless"

    def run_pass(self, dry_run=False):
        current = autopilot_settings.load(self.root)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                return rounds.Pass(self.root, self.gh_server.client(), current, self.adapter, dry_run=dry_run,
                                   launcher=self.launcher).run()
        finally:
            self.pass_output.append(out.getvalue())

    def started(self, number, start=0):
        path = self.out / ("%d.started-%d" % (number, start))
        self.assertTrue(wait_for(path.is_file), "the fake agent did not start (#%d, start %d)" % (number, start))
        return json.loads(path.read_text(encoding="utf-8"))

    def session(self, number):
        return launchers.load(self.root, "demo@%d" % number)

    def dead(self, number):
        self.assertTrue(wait_for(lambda: not launchers.alive(self.session(number))), "the fake agent did not end")

    def finished(self, number):
        path = finish.record_path(self.root, "demo", number)
        self.assertTrue(wait_for(path.is_file), "the fake agent did not finish")

    def record(self, number):
        return json.loads(rounds.record_file(self.root, "demo@%d" % number).read_text(encoding="utf-8"))

    def edit_record(self, number, **changes):
        data = self.record(number)
        data.update(changes)
        write(rounds.record_file(self.root, "demo@%d" % number), json.dumps(data))

    def history(self):
        return rounds._rows(rounds.history_file(self.root))

    def writes(self):
        return [(r.method, r.path) for r in self.gh_server.requests if r.method != "GET" and r.path != "/graphql"]


class LaunchTest(PassCase):
    def test_launches_in_order_record_label_session(self):
        self.issue(7)
        self.agent_does(7, "work")
        seen = []

        def add(request):
            seen.append((rounds.record_file(self.root, "demo@7").is_file(), (self.out / "7.count").exists()))
            self.fake.items[7]["labels"].append({"name": "in-progress"})
            return 200, []
        self.routes[("POST", "%s/issues/7/labels" % BASE)] = add
        self.run_pass()
        self.started(7)
        self.assertEqual(seen, [(True, False)], "the record goes before in-progress, and in-progress before the session")
        record = self.record(7)
        self.assertEqual((record["kind"], record["model"], record["effort"]), ("issue", "fake-large", "medium"))
        self.assertTrue(launchers.alive(self.session(7)))
        prompt = self.adapter.prompts[0]
        self.assertIn("itm autopilot task demo@7", prompt)
        self.assertIn("mode merge", prompt)
        self.assertNotIn("Issue 7", prompt, "the title, written by someone else, is not in the prompt")

    def test_the_models_catalog_picks_the_level_and_the_effort(self):
        write(self.root / "catalog" / "models.tsv",
              "request\tbug\tmedium\tmedium\thigh\nrequest\tdocs\tsmall\tlow\n")
        self.issue(7, labels=("bug",))
        self.issue(8, labels=("docs",))
        self.issue(9)
        for number in (7, 8, 9):
            self.agent_does(number, "work")
        self.run_pass()
        # The record is written before the session opens: nothing to wait for.
        record = self.record(7)
        self.assertEqual((record["request_type"], record["model"], record["effort"], record["raise_to"]),
                         ("bug", "fake-medium", "medium", "high"))
        record = self.record(8)
        self.assertEqual((record["request_type"], record["model"], record["effort"]), ("docs", "fake-small", "low"))

    def test_a_malformed_models_catalog_launches_nothing(self):
        write(self.root / "catalog" / "models.tsv", "request\tbug\tmedium\n")
        self.issue(7)
        self.agent_does(7, "work")
        self.assertEqual(self.run_pass(), 1)
        self.assertFalse(rounds.record_file(self.root, "demo@7").exists())
        self.assertEqual(self.writes(), [])
        text, attention = rounds.doctor_line(self.root)
        self.assertTrue(attention)
        self.assertIn("catalog/models.tsv, line 1", text)

    def test_an_agent_that_cannot_launch_takes_no_issue(self):
        # Asked before taking any: the issue keeps no in-progress, no comment and no needs-person.
        self.issue(7)
        self.issue(8)
        self.agent_does(7, "work")
        with mock.patch.object(self.adapter, "not_launchable", return_value="no terminal for it") as asked:
            self.run_pass()
        self.assertEqual(asked.call_args[0][1], self.launcher)
        self.assertFalse(rounds.record_file(self.root, "demo@7").exists())
        self.assertFalse(rounds.record_file(self.root, "demo@8").exists())
        self.assertEqual(self.writes(), [])
        self.assertIn("nothing is launched: no terminal for it", self.pass_output[-1])

    def test_a_label_github_does_not_take_is_tried_again(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.routes[("POST", "%s/issues/7/labels" % BASE)] = lambda r: (500, {"message": "boom"})
        self.run_pass()
        self.assertFalse((self.out / "7.count").exists(), "without in-progress the session is not opened")
        self.assertFalse(rounds.record_file(self.root, "demo@7").exists())
        self.writable(7)
        self.run_pass()
        self.started(7)
        self.assertEqual(self.labels(7), ["in-progress"])

    def test_a_pass_that_died_after_the_record_leaves_no_orphan(self):
        self.issue(7)
        write(rounds.record_file(self.root, "demo@7"), json.dumps({
            "repo": "%s/demo" % OWNER, "name": "demo@7", "number": 7, "kind": "issue", "session_id": "x",
            "started": int(time.time()) - 60}))
        self.run_pass()
        self.assertIn("needs-person", self.labels(7))
        self.assertIn("did not start", self.comments[-1][1])

    def test_a_session_that_cannot_be_opened_is_needs_person(self):
        self.issue(7)
        with mock.patch.object(launchers, "launch", side_effect=ItmError("no launcher today")):
            self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("no launcher today", self.comments[-1][1])

    def test_mode_pr_says_so_in_the_prompt(self):
        self.catalog("demo\t%s\tpr\t1\n" % APPROVER)
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.assertIn("mode pr", self.adapter.prompts[0])
        self.assertIn("--needs-person", self.adapter.prompts[0])
        self.assertIn("do not merge", self.adapter.prompts[0])

    def test_the_prompt_says_its_time_limit(self):
        """The session knows when it is cut, and what to do before (#157)."""
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        started = self.record(7)["started"]
        prompt = self.adapter.prompts[0]
        self.assertIn("started at %s and is cut at %s, after 2 hours" % (
            rounds._clock(started), rounds._clock(started + 2 * 3600)), prompt)
        self.assertIn('itm autopilot finish 7 --needs-person "<what is done and what is missing>"', prompt)
        self.assertIn("Every itm command you run says how much is left", prompt)

    def test_the_prompt_says_how_to_report_without_stopping(self):
        """The session learns that the command exists and when to use it (#156)."""
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.assertIn('itm autopilot report 7 "<what happened, in one line>"', self.adapter.prompts[0])
        self.assertIn("did not stop the work but is not right", self.adapter.prompts[0])


class ReservedZoneTest(PassCase):
    ZONE = "## Zone\n\n- `infra/main.tf`\n"

    def test_said_once_and_launched_after_the_go_ahead(self):
        self.agent_does(1, "work")
        self.issue(1, body=self.ZONE)
        self.assertEqual(self.run_pass(dry_run=True), 0)
        self.assertEqual(self.writes(), [])
        for _ in range(3):
            self.assertEqual(self.run_pass(), 0)
        self.assertEqual([number for number, _ in self.comments], [1])
        self.assertIn("its whole zone is reserved for the person", self.comments[0][1])
        self.assertIn("`infra/main.tf`: the infrastructure", self.comments[0][1])
        self.assertEqual(self.labels(1), [])
        self.assertIsNone(self.session(1))
        self.fake.comments[1].append({"node_id": "G1", "user": {"login": APPROVER},
                                      "created_at": self.fake.tick(), "body": "/itm go-ahead"})
        self.run_pass()
        self.started(1)
        self.assertEqual(self.labels(1), ["in-progress"])
        self.assertEqual(len(self.comments), 1)

    def test_a_notice_of_someone_else_does_not_silence_it(self):
        self.issue(1, body=self.ZONE)
        self.fake.comments[1] = [{"node_id": "X", "user": {"login": "someone-else"}, "created_at": self.fake.tick(),
                                  "body": reserved.MARKER}]
        self.run_pass()
        self.assertEqual(len(self.comments), 1)

    def test_a_notice_of_another_approver_counts(self):
        self.catalog("demo\t%s,other-approver\tmerge\t2\n" % APPROVER)
        self.issue(1, body=self.ZONE)
        self.fake.comments[1] = [{"node_id": "X", "user": {"login": "other-approver"},
                                  "created_at": self.fake.tick(), "body": reserved.MARKER}]
        self.run_pass()
        self.assertEqual(self.comments, [])

    def test_one_free_path_is_launched(self):
        self.agent_does(1, "work")
        self.issue(1, body=self.ZONE + "- `src/app`\n")
        self.run_pass()
        self.started(1)
        self.assertEqual(self.comments, [])


class BrakeTest(PassCase):
    def launched_nothing(self):
        self.assertEqual(self.writes(), [])
        self.assertFalse((self.out / "7.count").exists())

    def test_paused(self):
        self.issue(7)
        rounds.pause(self.root, "testing")
        self.run_pass()
        self.launched_nothing()

    def test_the_sessions_cap(self):
        write(self.root / "itm.env", "ITM_AUTOPILOT_SESSIONS=1\n")
        self.issue(7)
        self.issue(8)
        self.agent_does(7, "work")
        self.agent_does(8, "work")
        self.run_pass()
        self.started(7)
        self.assertFalse((self.out / "8.count").exists())
        self.run_pass()
        self.assertFalse((self.out / "8.count").exists())

    def test_there_is_no_daily_cap(self):
        # The old setting and the old record of launches: neither stops a launch.
        write(self.root / "itm.env", "ITM_AUTOPILOT_DAILY=1\n")
        old = rounds.state_dir(self.root) / "launches.jsonl"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("".join(json.dumps({"at": int(time.time()), "name": "demo@%d" % n}) + "\n"
                               for n in range(1, 4)), encoding="utf-8")
        self.issue(7)
        self.agent_does(7, "work")
        with contextlib.redirect_stderr(io.StringIO()):
            self.run_pass()
        self.started(7)
        self.assertNotIn("launched today", self.pass_output[-1])

    def test_a_dry_run_launches_up_to_the_free_sessions(self):
        # Without the daily cap, only the sessions limit what a dry run would launch.
        self.catalog("demo\t%s\tmerge\t3\n" % APPROVER)
        write(self.root / "itm.env", "ITM_AUTOPILOT_SESSIONS=2\n")
        for number in (7, 8, 9):
            self.issue(number)
        before = self.writes()
        self.run_pass(dry_run=True)
        self.assertEqual(self.pass_output[-1].count("would launch"), 2)
        self.assertEqual(self.writes(), before)

    def test_the_budget_of_the_agent(self):
        self.adapter.allowed = (False, "the week is at 90%")
        self.issue(7)
        self.run_pass()
        self.launched_nothing()

    def blocked(self):
        return json.loads(rounds.last_pass_file(self.root).read_text(encoding="utf-8"))["blocked"]

    def test_a_clean_git_work_folder_launches(self):
        self.git_work_folder()
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.assertIsNone(self.blocked())

    def test_a_work_folder_on_a_work_branch(self):
        self.git_work_folder()
        self.git("checkout", "-q", "-b", "feature/rules")
        self.issue(7)
        self.run_pass()
        self.launched_nothing()
        self.assertIn("the work folder is on feature/rules, not on its default branch main", self.blocked())

    def test_a_work_folder_with_a_commit_not_pushed(self):
        self.git_work_folder()
        write(self.root / "notes.txt", "local\n")
        self.git("add", "notes.txt")
        self.git("commit", "-q", "-m", "not pushed")
        self.issue(7)
        self.run_pass()
        self.launched_nothing()
        self.assertIn("1 commit that is not on origin/main", self.blocked())

    def test_a_git_work_folder_without_a_remote(self):
        self.git_work_folder(remote=False)
        self.issue(7)
        self.run_pass()
        self.launched_nothing()
        self.assertIn("no default branch on origin", self.blocked())

    def test_a_work_folder_with_changes(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.issue(7)
        self.run_pass()
        self.launched_nothing()
        self.assertIn("not committed", rounds.work_folder_not_clean(self.root))


class EndTest(PassCase):
    def test_merged_and_verified(self):
        self.issue(7, labels=())
        self.agent_does(7, "merged:12")
        self.run_pass()
        self.finished(7)
        self.pull(12)
        self.fake.items[7]["state"], self.fake.items[7]["state_reason"] = "closed", "completed"
        write(images.folder(self.root, "demo", 7) / "1-abc.png", "image")
        self.run_pass()
        self.assertFalse(images.folder(self.root, "demo", 7).exists(), "its images go with the session")
        self.assertEqual(self.labels(7), [])
        self.assertEqual(self.comments, [])
        self.assertTrue((self.out / "7.interrupted").exists(), "the session that finished is cut")
        row = self.history()[-1]
        self.assertEqual((row["end"], row["pr"], row["cost_usd"]), ("merged", 12, 0.25))
        self.assertEqual(row["catch_up"], FakeAdapter.CATCH_UP)
        self.assertTrue(self.record(7)["closed"])

    def test_a_claimed_merge_that_is_not_one(self):
        self.issue(7)
        self.agent_does(7, "merged:12")
        self.run_pass()
        self.finished(7)
        self.pull(12, merged=False)
        self.run_pass()
        self.assertEqual(self.labels(7), ["in-progress"], "checked again in the next pass")
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("is not merged", self.comments[-1][1])

    def test_a_revert_removes_revert(self):
        self.fake.pull(20, labels=["revert"])
        self.fake.labeled(20, "revert", APPROVER)
        self.writable(20)
        self.agent_does(20, "merged:21")
        self.run_pass()
        self.assertEqual(self.record(20)["kind"], "revert")
        self.finished(20)
        self.pull(21)
        self.run_pass()
        self.assertEqual(self.labels(20), [])
        self.assertIn(("remove", 20, "revert"), self.events)

    def test_needs_person_with_the_reason(self):
        self.issue(7)
        self.agent_does(7, "needs:the schema needs a decision")
        self.run_pass()
        self.finished(7)
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("the schema needs a decision", self.comments[-1][1])

    def test_a_reason_that_does_not_pass_the_policy(self):
        self.issue(7)
        self.agent_does(7, "needs:the token is " + FAKE_SECRET)
        self.run_pass()
        self.finished(7)
        self.run_pass()
        self.assertNotIn(FAKE_SECRET, self.comments[-1][1])
        self.assertIn(rounds.FIXED_REASON, self.comments[-1][1])
        self.assertIn(FAKE_SECRET, self.history()[-1]["reason"], "the history keeps it, locally")

    def test_quiet_after_its_turn(self):
        self.issue(7)
        self.agent_does(7, "idle")
        self.run_pass()
        turn = self.out / (self.record(7)["session_id"] + ".turn")
        self.assertTrue(wait_for(turn.is_file))
        self.run_pass()
        self.assertIn("in-progress", self.labels(7), "quiet for less than the minutes: it keeps running")
        old = time.time() - 21 * 60
        os.utime(str(turn), (old, old))
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("stayed quiet", self.comments[-1][1])
        self.assertTrue((self.out / "7.interrupted").exists())

    def test_past_the_hours_it_is_cut_with_ctrl_c(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.run_pass()
        self.assertIn("in-progress", self.labels(7))
        self.edit_record(7, started=int(time.time()) - 3 * 3600)
        self.run_pass()
        self.assertTrue((self.out / "7.interrupted").exists(), "it is cut with Ctrl+C first")
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("more than 2 hours", self.comments[-1][1])

    def test_warned_once_before_the_cut_and_cut_after(self):
        """Headless: nothing can be written to it, so it is not asked again;
        the session sees the time in its itm commands (#157)."""
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.run_pass()
        self.assertNotIn("warned", self.record(7), "far from the cut: no warning")
        self.edit_record(7, started=int(time.time()) - 2 * 3600 + 15 * 60)
        self.run_pass()
        record = self.record(7)
        self.assertTrue(record.get("warned") and record.get("warned_unsent"))
        self.assertIn("its launcher cannot write to it", self.pass_output[-1])
        self.run_pass()
        self.assertNotIn("cannot write to it", self.pass_output[-1], "only once")
        self.assertEqual(self.labels(7), ["in-progress"], "the warning does not end it")
        self.edit_record(7, started=int(time.time()) - 3 * 3600)
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"], "the cut stays as the backstop")

    def test_the_warning_minutes_are_a_setting(self):
        with open(str(self.root / "itm.env"), "a", encoding="utf-8") as handle:
            handle.write("\nITM_AUTOPILOT_WARN=5\n")
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.edit_record(7, started=int(time.time()) - 2 * 3600 + 15 * 60)
        self.run_pass()
        self.assertNotIn("warned", self.record(7), "15 minutes left, it warns at 5")
        self.edit_record(7, started=int(time.time()) - 2 * 3600 + 4 * 60)
        self.run_pass(dry_run=True)
        self.assertIn("would warn demo@7: it is cut in 3 min", self.pass_output[-1])
        self.assertNotIn("warned", self.record(7), "a dry run changes nothing")

    def test_a_short_cap_is_not_warned_at_launch(self):
        with open(str(self.root / "itm.env"), "a", encoding="utf-8") as handle:
            handle.write("\nITM_AUTOPILOT_HOURS=0.5\n")
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.run_pass()
        self.assertNotIn("warned", self.record(7), "20 minutes of 30 left: warned at half the hours, not now")
        self.edit_record(7, started=int(time.time()) - 16 * 60)
        self.run_pass()
        self.assertIn("warned", self.record(7))

    def test_a_close_that_failed_goes_on_with_what_it_decided(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.edit_record(7, started=int(time.time()) - 3 * 3600)
        working = self.routes[("POST", "%s/issues/7/comments" % BASE)]
        self.routes[("POST", "%s/issues/7/comments" % BASE)] = lambda r: (500, {"message": "boom"})
        self.run_pass()
        self.assertEqual(self.comments, [])
        self.assertEqual(self.labels(7), ["needs-person"])
        self.routes[("POST", "%s/issues/7/comments" % BASE)] = working
        self.run_pass()
        self.assertEqual(len(self.comments), 1)
        self.assertIn("more than 2 hours", self.comments[-1][1])
        self.assertEqual([row["end"] for row in self.history()], ["needs-person"])

    def test_a_record_of_an_earlier_session_is_not_this_ones(self):
        write(finish.record_path(self.root, "demo", 7), json.dumps(
            {"repo": "demo", "issue": 7, "end": "needs-person", "reason": "old", "at": "2020-01-01T00:00:00Z"}))
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.run_pass()
        self.assertEqual(self.labels(7), ["in-progress"])


class FailureOutputTest(unittest.TestCase):
    """A pass test that fails says what its passes printed (#148)."""

    def test_the_output_of_the_passes_goes_with_the_failure(self):
        class Failing(PassCase):
            def test_fails(self):
                self.issue(7)
                self.agent_does(7, "work")
                self.run_pass()
                self.started(7)
                self.fail("on purpose")

            def test_passes(self):
                self.issue(7)
                self.agent_does(7, "work")
                self.run_pass()
                self.started(7)
        result = unittest.TestResult()
        unittest.TestSuite([Failing("test_fails"), Failing("test_passes")]).run(result)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        trace = result.failures[0][1]
        self.assertIn("on purpose", trace)
        self.assertIn("What the passes of the test printed:\n--- pass 1 ---\n", trace)
        self.assertIn("demo#7", trace)


class CommandLauncherPassTest(PassCase):
    """The same pass through the command launcher: the fake terminal of
    test_launchers opens, checks and closes the sessions."""
    launcher = "command"

    def setUp(self):
        super().setUp()
        text, self.state = command_launcher(self.tmp)
        with open(str(self.root / "itm.env"), "a", encoding="utf-8") as handle:
            handle.write("\n" + text)

    def test_opened_checked_and_closed_through_the_templates(self):
        self.issue(7, labels=())
        self.agent_does(7, "merged:12")
        self.run_pass()
        self.finished(7)
        session = self.session(7)
        self.assertEqual((session["launcher"], self.record(7)["launcher"]), ("command", "command"))
        self.assertEqual([c[0] for c in calls(self.state)], ["open"])
        self.pull(12)
        self.fake.items[7]["state"], self.fake.items[7]["state_reason"] = "closed", "completed"
        self.run_pass()
        self.assertTrue((self.out / "7.interrupted").exists(), "the session that finished is cut")
        self.assertIn(["close", session["target"]], calls(self.state))
        self.assertIn(["alive", session["target"]], calls(self.state))
        self.assertEqual(self.history()[-1]["end"], "merged")

    def test_warned_through_the_send_template_once(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        handle = self.session(7)["target"]
        self.edit_record(7, started=int(time.time()) - 2 * 3600 + 10 * 60)
        (self.state / "fail-send").touch()
        self.run_pass()
        self.assertNotIn("warned", self.record(7))
        self.assertIn("could not be warned of its cut; the next pass tries again", self.pass_output[-1])
        (self.state / "fail-send").unlink()
        self.run_pass()
        self.assertIn("warned: demo@7 is cut in", self.pass_output[-1])
        sent = [c for c in calls(self.state) if c[0] == "send"]
        self.assertEqual([c[1] for c in sent], [handle, handle], "the failed one, and the one that was written")
        self.assertIn("This session is cut in", sent[-1][2])
        self.assertIn("itm autopilot finish 7 --needs-person", sent[-1][2])
        self.assertNotIn("\n", sent[-1][2], "one line: Enter would send it halfway")
        self.assertNotIn("warned_unsent", self.record(7))
        self.run_pass()
        self.assertEqual(len([c for c in calls(self.state) if c[0] == "send"]), 2, "only once")

    def test_a_template_that_fails_leaves_it_not_launched_with_the_reason(self):
        self.issue(7)
        self.agent_does(7, "work")
        (self.state / "fail-open").touch()
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("the fake terminal refuses to open", self.comments[-1][1])
        self.assertFalse((self.out / "7.count").exists(), "nothing was started")

    def test_a_missing_template_launches_nothing(self):
        text = (self.root / "itm.env").read_text(encoding="utf-8")
        write(self.root / "itm.env", "\n".join(line for line in text.splitlines()
                                               if not line.startswith("ITM_AUTOPILOT_COMMAND_CLOSE=")) + "\n")
        self.issue(7)
        self.agent_does(7, "work")
        self.launcher = None
        self.run_pass()
        self.assertEqual(calls(self.state), [])
        self.assertNotIn(("POST", "%s/issues/7/labels" % BASE), self.writes())

    def test_status_says_what_the_screen_waits_for(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        self.adapter.screen = agents.ClaudeCode().screen
        for screen, expected in ((" Do you want to proceed?\n \u276f 1. Yes\n", "demo@7: waits for a permission"),
                                 ("\u273b Thinking\u2026 (12s \u00b7 \u2193 3.1k tokens)\n", "demo@7: working"),
                                 ("\u25cf Done.\n\n> \n", "demo@7: its turn ended: it waits for the person")):
            write(self.state / "screen", screen)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                autopilot_status.show_sessions(self.root, None)
            self.assertIn("Running:\n  %s\n" % expected, out.getvalue())
        (self.state / "fail-read").touch()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            autopilot_status.show_sessions(self.root, None)
        self.assertIn("demo@7: its screen could not be read", out.getvalue())


class KeptWindowCases:
    """A session that ends as needs-person with its process alive keeps its
    window for the person, out of the caps, until its issue is closed or
    loses needs-person; a close that fails is tried again. The same cases
    for each launcher with a window."""

    def window_there(self, session):
        raise NotImplementedError

    def break_close(self):
        """Make closing the window fail; returns the function that heals it."""
        raise NotImplementedError

    def kept_one(self):
        with open(str(self.root / "itm.env"), "a", encoding="utf-8") as handle:
            handle.write("ITM_AUTOPILOT_SESSIONS=1\n")
        self.issue(7)
        self.agent_does(7, "needs:the schema needs a decision")
        self.run_pass()
        self.finished(7)
        self.issue(8)
        self.agent_does(8, "work")
        self.run_pass()
        return self.session(7)

    def test_needs_person_keeps_its_process_and_window(self):
        session = self.kept_one()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("the schema needs a decision", self.comments[-1][1])
        self.assertTrue(launchers.alive(session), "the agent is not cut")
        self.assertFalse((self.out / "7.interrupted").exists())
        self.assertTrue(self.window_there(session), "its window stays open")
        record = self.record(7)
        self.assertTrue(record["closed"] and record["kept"])
        self.started(8)  # its slot is free: the cap is one session
        self.run_pass()
        self.assertTrue(launchers.alive(session), "the next pass keeps it while the issue waits")
        last = json.loads(rounds.last_pass_file(self.root).read_text(encoding="utf-8"))
        self.assertEqual((last["running"], last["kept"]), (["demo@8"], ["demo@7"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            autopilot_status.show_sessions(self.root, None)
        self.assertIn("Kept open for the person", out.getvalue())
        self.assertIn("demo@7: waits for the person", out.getvalue())

    def released(self, session):
        self.assertTrue(wait_for(lambda: not launchers.alive(session)))
        self.assertTrue((self.out / "7.interrupted").exists(), "it is cut with Ctrl+C first")
        self.assertFalse(self.window_there(session), "its window is closed")
        self.assertTrue(self.record(7)["released"])
        self.assertNotIn("demo@7", rounds.kept_records(self.root))

    def test_closing_the_issue_releases_it(self):
        session = self.kept_one()
        self.fake.items[7]["state"] = "closed"
        self.run_pass()
        self.released(session)

    def test_answered_and_merged_its_images_go(self):
        session = self.kept_one()
        write(images.folder(self.root, "demo", 7) / "1-abc.png", "image")
        self.run_pass()
        self.assertTrue(images.folder(self.root, "demo", 7).exists(), "they stay while it waits")
        write(finish.record_path(self.root, "demo", 7), json.dumps(
            {"repo": "demo", "issue": 7, "end": "merged", "pull_request": 12}))
        self.pull(12)
        self.fake.items[7]["state"], self.fake.items[7]["state_reason"] = "closed", "completed"
        self.run_pass()
        self.released(session)
        self.assertTrue(self.record(7)["merged_after"])
        self.assertFalse(images.folder(self.root, "demo", 7).exists())

    def test_removing_needs_person_releases_it(self):
        session = self.kept_one()
        self.fake.items[7]["labels"] = []
        self.run_pass()
        self.released(session)
        self.assertEqual(self.record(7)["release"], "the label needs-person was removed")

    def test_a_close_that_fails_is_tried_again(self):
        session = self.kept_one()
        self.fake.items[7]["labels"] = []
        heal = self.break_close()
        self.run_pass()
        self.assertTrue(self.window_there(session), "its window is still there")
        record = self.record(7)
        self.assertFalse(record.get("released"))
        self.assertEqual(record["release"], "the label needs-person was removed")
        self.assertIn("demo@7", json.loads(rounds.last_pass_file(self.root).read_text(encoding="utf-8"))["kept"])
        heal()
        self.run_pass()
        self.released(session)

    def test_its_issue_is_not_launched_while_the_close_is_pending(self):
        self.issue(7)
        self.agent_does(7, "needs:a decision", "work")
        self.run_pass()
        self.finished(7)
        self.run_pass()
        session = self.session(7)
        self.assertTrue(self.record(7)["kept"])
        self.fake.items[7]["labels"] = []
        heal = self.break_close()
        self.run_pass()
        self.assertEqual((self.out / "7.count").read_text(), "1", "not launched over the session kept")
        self.assertTrue(self.window_there(session))
        self.assertTrue(self.record(7)["release"])
        heal()
        self.run_pass()
        # Released, the same pass takes the issue again (a new record).
        self.assertTrue(wait_for(lambda: not launchers.alive(session)))
        self.assertTrue((self.out / "7.interrupted").exists(), "it is cut with Ctrl+C first")
        self.started(7, 1)
        self.assertNotEqual(self.session(7)["pid"], session["pid"])

    def test_a_dry_run_neither_keeps_nor_releases(self):
        self.issue(7)
        self.agent_does(7, "needs:a decision")
        self.run_pass()
        self.finished(7)
        self.run_pass(dry_run=True)
        self.assertFalse(self.record(7).get("closed"))
        self.run_pass()
        session = self.session(7)
        self.fake.items[7]["state"] = "closed"
        before = self.writes()
        self.run_pass(dry_run=True)
        self.assertEqual(self.writes(), before)
        self.assertTrue(launchers.alive(session))
        self.assertTrue(self.window_there(session))
        self.assertFalse(self.record(7).get("release"))

    def test_quiet_after_its_turn_it_is_kept(self):
        self.issue(7)
        self.agent_does(7, "idle")
        self.run_pass()
        turn = self.out / (self.record(7)["session_id"] + ".turn")
        self.assertTrue(wait_for(turn.is_file))
        old = time.time() - 21 * 60
        os.utime(str(turn), (old, old))
        self.run_pass()
        session = self.session(7)
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("stayed quiet", self.comments[-1][1])
        self.assertTrue(launchers.alive(session))
        self.assertTrue(self.window_there(session))
        self.assertTrue(self.record(7)["kept"])

    def test_cut_by_the_hours_it_is_still_closed(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        session = self.session(7)
        self.edit_record(7, started=int(time.time()) - 3 * 3600)
        self.run_pass()
        self.assertTrue((self.out / "7.interrupted").exists())
        self.assertFalse(self.window_there(session))
        self.assertFalse(self.record(7).get("kept"))


class CommandKeptWindowTest(KeptWindowCases, PassCase):
    launcher = "command"

    def setUp(self):
        super().setUp()
        text, self.state = command_launcher(self.tmp)
        with open(str(self.root / "itm.env"), "a", encoding="utf-8") as handle:
            handle.write("\n" + text)

    def window_there(self, session):
        return (self.state / session["target"]).exists()

    def break_close(self):
        flag = self.state / "fail-close"
        flag.touch()
        return flag.unlink

    def test_a_window_the_person_closed_is_forgotten(self):
        session = self.kept_one()
        processes.kill_tree(session["pid"])
        self.assertTrue(wait_for(lambda: not launchers.alive(session)))
        (self.state / session["target"]).unlink()
        self.run_pass()
        self.assertTrue(self.record(7)["released"])
        self.assertNotIn(["close", session["target"]], calls(self.state))


@unittest.skipIf(os.name == "nt", "tmux does not run on Windows")
class TmuxKeptWindowTest(KeptWindowCases, PassCase):
    launcher = "tmux"

    def setUp(self):
        if not shutil.which("tmux"):
            if os.environ.get("ITM_TEST_TMUX"):
                self.fail("ITM_TEST_TMUX is set and tmux is not installed")
            self.skipTest("tmux is not installed")
        super().setUp()
        # A tmux server of its own, never the one of the person.
        socket_dir = Path(tempfile.mkdtemp(prefix="itm-tmux-", dir="/tmp"))
        patcher = mock.patch.dict(os.environ, {"TMUX_TMPDIR": str(socket_dir)})
        patcher.start()
        os.environ.pop("TMUX", None)
        self.addCleanup(shutil.rmtree, str(socket_dir), True)
        self.addCleanup(patcher.stop)
        self.addCleanup(subprocess.run, ["tmux", "kill-server"], stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)

    def window_there(self, session):
        windows = subprocess.run(["tmux", "list-windows", "-a", "-F", "#{window_id}"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL).stdout.decode().split()
        return session["target"] in windows

    def break_close(self):
        """tmux does not answer: neither the Ctrl+C nor the close go."""
        def broken(arguments):
            raise ItmError("tmux could not run: it does not answer.")
        patcher = mock.patch.object(launchers, "_tmux", broken)
        patcher.start()
        self.addCleanup(patcher.stop)
        return patcher.stop


class ReadyTemplatePassTest(PassCase):
    """ITM_AUTOPILOT_COMMAND_READY that fails (the terminal application is
    closed): like a pause, without spending anything. Nothing is launched,
    labeled or resumed, and status and doctor say why and since when."""
    launcher = "command"

    def setUp(self):
        super().setUp()
        ready = [sys.executable, str(self.tmp / "terminal.py"), "ready", str(self.tmp / "terminal-state")]
        text, self.state = command_launcher(self.tmp, {"READY": ready})
        with open(str(self.root / "itm.env"), "a", encoding="utf-8") as handle:
            handle.write("\n" + text + "ITM_AUTOPILOT_COMMAND_READY_KEY=result.runtime.reachable\n")

    def closed(self):
        (self.state / "unreachable").touch()

    def opened(self):
        (self.state / "unreachable").unlink()

    def test_a_pass_with_candidates_launches_and_labels_nothing_and_says_why(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.closed()
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual([c[0] for c in calls(self.state)], ["ready"], "only the ready template ran")
        self.assertEqual(self.labels(7), [])
        self.assertEqual(self.writes(), [])
        self.assertFalse(rounds.record_file(self.root, "demo@7").exists())
        last = json.loads(rounds.last_pass_file(self.root).read_text(encoding="utf-8"))
        self.assertIn("the terminal application is not ready since", last["blocked"])
        self.assertIn("answered false at result.runtime.reachable", last["blocked"])
        since = rounds.not_ready_since(self.root)["since"]
        text, attention = rounds.doctor_line(self.root)
        self.assertTrue(attention)
        self.assertIn("it neither launches nor resumes: the terminal application is not ready since", text)
        code, out, err = self.itm("doctor")
        self.assertIn("it neither launches nor resumes", out)
        code, out, err = self.itm("autopilot", "status")
        self.assertEqual(code, 0, err)
        self.assertIn("Nothing would launch or be resumed: the terminal application is not ready since", out)
        # A second pass keeps the first since.
        self.run_pass()
        self.assertEqual(rounds.not_ready_since(self.root)["since"], since)
        self.opened()
        self.run_pass()
        self.started(7)
        self.assertEqual(self.labels(7), ["in-progress"])
        self.assertIsNone(rounds.not_ready_since(self.root))
        self.assertNotIn("not ready", rounds.doctor_line(self.root)[0])

    def test_a_session_that_died_while_closed_is_resumed_when_it_is_back(self):
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.started(7)
        self.dead(7)
        self.closed()
        self.run_pass()
        self.run_pass()
        self.assertFalse((self.out / "7.started-1").exists(), "not resumed while the application is closed")
        self.assertIsNone(self.record(7)["resumed"], "its one resume is not spent")
        self.assertEqual(self.labels(7), ["in-progress"])
        self.assertEqual(self.comments, [])
        self.assertEqual(self.history(), [])
        self.opened()
        self.run_pass()
        self.assertIn("--resume", self.started(7, 1)["argv"])
        self.assertEqual(self.labels(7), ["in-progress"])

    def test_a_dry_run_runs_it_and_writes_nothing(self):
        self.issue(7)
        self.closed()
        self.run_pass(dry_run=True)
        self.assertEqual([c[0] for c in calls(self.state)], ["ready"])
        self.assertFalse(rounds.not_ready_file(self.root).exists())
        self.assertFalse(rounds.last_pass_file(self.root).exists())


class ResumeTest(PassCase):
    def test_resumed_once_then_needs_person(self):
        self.issue(7)
        self.agent_does(7, "die", "die")
        self.run_pass()
        self.started(7)
        self.dead(7)
        self.run_pass()
        second = self.started(7, 1)
        self.assertIn("--resume", second["argv"])
        self.assertEqual(second["argv"][0], self.record(7)["session_id"], "the same conversation")
        self.assertIn("resumes it once", self.adapter.prompts[-1])
        started = self.record(7)["started"]
        self.assertIn("is cut at %s, after 2 hours" % rounds._clock(started + 2 * 3600), self.adapter.prompts[-1],
                      "the resume does not add time, and says so")
        self.assertEqual(self.labels(7), ["in-progress"])
        self.dead(7)
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("died twice", self.comments[-1][1])
        self.assertFalse((self.out / "7.started-2").exists())

    def test_resumed_and_still_running(self):
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.dead(7)
        self.run_pass()
        self.started(7, 1)
        self.run_pass()
        self.assertEqual(self.labels(7), ["in-progress"])
        self.assertEqual([row["end"] for row in self.history()], ["resumed"])
        self.assertIsNone(self.history()[0]["catch_up"], "read once, when the session is closed")

    def test_resumed_with_the_agent_it_was_launched_with(self):
        # The configured agent changes while the session is out: the resume
        # goes to the agent of its record, never to the new one.
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.started(7)
        self.dead(7)
        launched = self.adapter
        other = OtherAdapter(self.script, self.out)
        self.adapter = other
        with mock.patch.dict(agents.ADAPTERS, {"fake": lambda cfg: launched}):
            self.run_pass()
        self.assertIn("--resume", self.started(7, 1)["argv"])
        self.assertIn("resumes it once", launched.prompts[-1])
        self.assertEqual(other.prompts, [], "the agent configured now is not used")
        self.assertEqual(self.record(7)["agent"], "fake")

    def test_not_resumed_while_its_agent_cannot_be_used(self):
        # Its agent is not available here: the resume waits, not spent.
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.started(7)
        self.dead(7)
        launched, other = self.adapter, OtherAdapter(self.script, self.out)
        self.adapter = other
        self.run_pass()
        self.assertIn("is not resumed: its agent fake cannot be used now", self.pass_output[-1])
        self.assertFalse((self.out / "7.started-1").exists())
        self.assertIsNone(self.record(7)["resumed"], "its one resume is not spent")
        self.assertEqual(self.labels(7), ["in-progress"])
        self.assertEqual(other.prompts, [])
        self.adapter = launched
        self.run_pass()
        self.assertIn("--resume", self.started(7, 1)["argv"])

    def test_the_id_the_agent_gave_the_session_is_kept_and_given_back(self):
        # Codex names its session itself: once found, the record keeps it, and
        # every later pass binds the adapter to it (a fork is never followed).
        self.issue(7)
        self.agent_does(7, "work")
        with mock.patch.object(self.adapter, "agent_id", return_value="agent-7"):
            self.run_pass()
            self.started(7)
            self.run_pass()
        self.assertEqual(self.record(7)["agent_id"], "agent-7")
        with mock.patch.object(self.adapter, "bind") as bind:
            self.run_pass()
        bind.assert_called_with(self.record(7)["session_id"], "agent-7")

    def test_the_usage_of_a_resumed_session_is_counted_once(self):
        # The agent reports the whole session: 100 tokens before the resume,
        # 150 at the close (50 after it). The history and the summary say 150.
        self.issue(7)
        self.agent_does(7, "die", "die")
        self.run_pass()
        self.started(7)
        self.dead(7)
        figures = iter([{"cost_usd": 1.0, "tokens": 100}, {"cost_usd": 1.5, "tokens": 150}])
        with mock.patch.object(self.adapter, "cost", side_effect=lambda session_id: next(figures)):
            self.run_pass()
            self.started(7, 1)
            self.dead(7)
            self.run_pass()
        self.assertEqual([(row["end"], row["tokens"], row["cost_usd"]) for row in self.history()],
                         [("resumed", 100, 1.0), ("needs-person", 50, 0.5)])
        lines = []
        autopilot_summary.summary(self.root, 7, out=lines.append)
        self.assertIn("1 resumed; cost reported USD 1.50, 150 tokens.", lines[0])

    def test_a_price_that_started_again_with_the_resume_is_not_subtracted(self):
        # A figure in USD below the one counted is the resumed process's own.
        self.issue(7)
        self.agent_does(7, "die", "die")
        self.run_pass()
        self.started(7)
        self.dead(7)
        figures = iter([{"cost_usd": 1.0, "tokens": 100}, {"cost_usd": 0.25, "tokens": 150}])
        with mock.patch.object(self.adapter, "cost", side_effect=lambda session_id: next(figures)):
            self.run_pass()
            self.started(7, 1)
            self.dead(7)
            self.run_pass()
        self.assertEqual([row["cost_usd"] for row in self.history()], [1.0, 0.25])

    def test_a_session_the_agent_cannot_tell_apart_does_not_spend_the_resume(self):
        # Codex with a fork of a session not bound yet: which one to resume is
        # not known. The resume waits, not spent, until the agent can tell.
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.started(7)
        self.dead(7)
        # The fork goes away right after it is asked: the pass says the reason
        # it read, not a second read.
        answers = iter(["2 Codex sessions carry the tag"])
        with mock.patch.object(self.adapter, "resume_blocked", side_effect=lambda sid: next(answers, None)):
            self.run_pass()
        self.assertIn("is not resumed: 2 Codex sessions carry the tag", self.pass_output[-1])
        self.assertNotIn("is not resumed: None", self.pass_output[-1])
        self.assertFalse((self.out / "7.started-1").exists())
        self.assertIsNone(self.record(7)["resumed"], "its one resume is not spent")
        self.assertEqual(self.history(), [])
        self.assertEqual(self.labels(7), ["in-progress"])
        self.run_pass()
        self.assertIn("--resume", self.started(7, 1)["argv"])

    def test_not_resumed_while_the_agent_cannot_launch_or_the_budget_is_closed(self):
        # The same check as a launch, and the one resume is not spent.
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.started(7)
        self.dead(7)
        for blocked in ({"not_launchable": "no terminal for it"}, {"budget": (False, "the week is spent")}):
            name, value = next(iter(blocked.items()))
            with mock.patch.object(self.adapter, name, return_value=value):
                self.run_pass()
            self.assertIn("is not resumed: %s" % (value if name == "not_launchable" else value[1]),
                          self.pass_output[-1])
            self.assertFalse((self.out / "7.started-1").exists())
            self.assertIsNone(self.record(7)["resumed"])
            self.assertEqual(self.labels(7), ["in-progress"])
        self.run_pass()
        self.assertIn("--resume", self.started(7, 1)["argv"])

    def test_not_resumed_with_manual(self):
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.dead(7)
        self.fake.items[7]["labels"].append({"name": "manual"})
        self.run_pass()
        self.assertFalse((self.out / "7.started-1").exists())
        self.assertIn("needs-person", self.labels(7))
        self.assertIn("manual", self.comments[-1][1])

    def test_not_resumed_off_the_default_branch(self):
        self.git_work_folder()
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.dead(7)
        self.git("checkout", "-q", "-b", "feature/rules")
        self.run_pass()
        self.assertFalse((self.out / "7.started-1").exists())
        self.assertIn("needs-person", self.labels(7))
        self.assertIn("not on its default branch", self.comments[-1][1])

    def test_not_resumed_past_the_hours(self):
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.dead(7)
        self.edit_record(7, started=int(time.time()) - 3 * 3600)
        self.run_pass()
        self.assertFalse((self.out / "7.started-1").exists())
        self.assertIn("hours cap", self.comments[-1][1])

    def test_two_fast_deaths_in_a_row_pause(self):
        self.issue(7)
        self.issue(8)
        self.agent_does(7, "die", "work")
        self.agent_does(8, "die", "work")
        self.run_pass()
        self.dead(7)
        self.dead(8)
        self.run_pass()
        self.assertIn("two sessions in a row died", rounds.paused(self.root))
        self.started(7, 1)
        self.started(8, 1)
        # The person resumes: the deaths before it do not count again. One
        # more fast death does not pause it.
        code, out, err = self.itm("autopilot", "resume")
        self.assertEqual(code, 0, err)
        self.catalog("demo\t%s\tmerge\t3\n" % APPROVER)
        write(self.root / "itm.env", "ITM_AUTOPILOT_SESSIONS=3\n")
        self.issue(9)
        self.agent_does(9, "die", "work")
        self.run_pass()
        self.dead(9)
        self.run_pass()
        self.started(9, 1)
        self.assertIsNone(rounds.paused(self.root))

    def test_one_fast_death_does_not_pause(self):
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.dead(7)
        self.run_pass()
        self.assertIsNone(rounds.paused(self.root))


class FailureTest(PassCase):
    def test_a_pass_that_cannot_go_on_says_why(self):
        self.issue(7)
        self.adapter.budget = mock.Mock(side_effect=ItmError("ITM_AUTOPILOT_WEEKLY_CAP is not a percentage"))
        self.assertEqual(self.run_pass(), 1)
        text, attention = rounds.doctor_line(self.root)
        self.assertTrue(attention)
        self.assertIn("not a percentage", text)

    def test_stop_goes_on_after_a_session_it_cannot_cut(self):
        self.issue(7)
        self.issue(8)
        self.agent_does(7, "work")
        self.agent_does(8, "work")
        self.run_pass()
        self.started(7)
        self.started(8)
        real = launchers.close
        calls = []

        def close(session, grace=launchers.GRACE):
            calls.append(session["name"])
            if len(calls) == 1:
                raise ItmError("could not be cut")
            return real(session, grace)
        with mock.patch.object(launchers, "close", close), \
                contextlib.redirect_stderr(io.StringIO()):
            cut = rounds.stop(self.root)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(cut), 1)


class ExtraDenialsTest(PassCase):
    """A malformed catalog/autopilot-deny.tsv: the hook of a session would
    deny every request, so nothing is launched or resumed until it is fixed."""

    BAD = "aws\\s+ssm\n"

    def test_a_malformed_file_stops_the_launch_and_doctor_says_so(self):
        self.issue(7)
        self.agent_does(7, "work")
        write(self.root / agents.EXTRA_DENIALS, self.BAD)
        self.assertEqual(self.run_pass(), 1)
        self.assertFalse((self.out / "7.count").exists(), "nothing is launched with the file malformed")
        self.assertFalse(rounds.record_file(self.root, "demo@7").exists())
        self.assertEqual(self.labels(7), [])
        text, attention = rounds.doctor_line(self.root)
        self.assertTrue(attention)
        self.assertIn("%s:1: two columns" % agents.EXTRA_DENIALS, text)
        write(self.root / agents.EXTRA_DENIALS, "aws\\s+ssm\tremote scripts\n")
        self.assertEqual(self.run_pass(), 0)
        self.started(7)
        text, _ = rounds.doctor_line(self.root)
        self.assertNotIn(agents.EXTRA_DENIALS, text)

    def test_a_malformed_file_does_not_spend_the_resume(self):
        self.issue(7)
        self.agent_does(7, "die", "work")
        self.run_pass()
        self.started(7)
        self.dead(7)
        write(self.root / agents.EXTRA_DENIALS, self.BAD)
        self.run_pass()
        self.assertFalse((self.out / "7.started-1").exists(), "not resumed with the file malformed")
        self.assertIsNone(self.record(7)["resumed"])
        self.assertEqual(self.labels(7), ["in-progress"])
        (self.root / agents.EXTRA_DENIALS).unlink()
        self.run_pass()
        self.assertIn("--resume", self.started(7, 1)["argv"])


class OrphanTest(PassCase):
    FOLDER = "0123456789abcdef"

    def mine(self, number, folder=FOLDER, author=APPROVER):
        """#number carries the marker of a work folder, then in-progress."""
        write(rounds.folder_id_file(self.root), self.FOLDER + "\n")
        self.fake.comments.setdefault(number, []).append({
            "user": {"login": author}, "created_at": self.fake.tick(),
            "body": candidates.owner_comment(folder, "issue")})
        self.fake.labeled(number, "in-progress", author, self.fake.tick())

    def test_in_progress_of_this_folder_without_a_session(self):
        self.issue(7, labels=["in-progress"])
        self.mine(7)
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("without a session", self.comments[-1][1])

    def test_a_closed_issue_only_loses_the_label(self):
        self.issue(7, labels=["in-progress"], state="closed", state_reason="completed")
        self.mine(7)
        self.run_pass()
        self.assertEqual(self.labels(7), [])
        self.assertEqual(self.comments, [])

    def test_in_progress_of_another_folder_or_by_hand_is_left_alone(self):
        self.catalog("demo\t%s\tmerge\t3\n" % APPROVER)
        self.issue(7, labels=["in-progress"], body="## Zone\n\n- `src`\n")
        self.mine(7, folder="fedcba9876543210")
        self.issue(8, labels=["in-progress"])
        self.fake.labeled(8, "in-progress", "someone-else")
        self.issue(9, labels=["in-progress"])
        self.mine(9, author="someone-else")  # this folder's id, written by another account
        self.issue(10, labels=["in-progress"], state="closed", state_reason="completed")
        self.mine(10, folder="fedcba9876543210")
        self.issue(11, body="## Zone\n\n- `src/app.py`\n")
        self.agent_does(11, "work")
        self.run_pass()
        for number in (7, 8, 9, 10):
            self.assertEqual(self.labels(number), ["in-progress"], "#%d" % number)
        self.assertEqual([n for n, _ in self.comments], [], "no comment on someone else's issue")
        self.assertFalse(rounds.record_file(self.root, "demo@11").exists(), "#11 waits for the zone of #7")

    def test_one_without_activity_is_only_reported(self):
        self.issue(7, labels=["in-progress"])
        self.fake.items[7]["updated_at"] = "2026-01-01T00:00:00Z"
        self.fake.labeled(7, "in-progress", "someone-else")
        self.run_pass()
        self.assertEqual(self.labels(7), ["in-progress"])
        self.assertIn("demo#7 is in progress elsewhere (marked by someone-else", self.pass_output[-1])
        self.assertIn("without activity for", self.pass_output[-1])
        self.fake.items[7]["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.run_pass()
        self.assertNotIn("without activity", self.pass_output[-1])

    def test_two_work_folders_leave_each_other_alone(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        folder = rounds.folder_id_file(self.root).read_text(encoding="utf-8").strip()
        marker = [c["body"] for c in self.fake.comments[7]]
        self.assertEqual(len(marker), 1)
        self.assertIn(candidates.MARKER % folder, marker[0])
        labeled = [e["created_at"] for e in self.fake.events[7] if e["event"] == "labeled"]
        self.assertLess(self.fake.comments[7][0]["created_at"], labeled[0], "the marker went before the label")
        # Another work folder: its own id and no record of #7.
        other = self.tmp / "other"
        shutil.copytree(str(self.root), str(other), ignore=shutil.ignore_patterns("sessions", "folder-id"))
        current = autopilot_settings.load(other)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rounds.Pass(other, self.gh_server.client(), current, self.adapter, launcher=self.launcher).orphans(
                current.repos[0])
        self.assertEqual(self.labels(7), ["in-progress"])
        self.assertEqual(len(self.fake.comments[7]), 1, out.getvalue())
        self.assertEqual(self.comments, [])
        # The first folder still holds it as its own.
        self.run_pass()
        self.assertEqual(self.labels(7), ["in-progress"])


class DryRunTest(PassCase):
    def test_no_writes_and_no_launch(self):
        self.catalog("demo\t%s\tmerge\t3\n" % APPROVER)
        self.issue(9)
        self.agent_does(9, "needs:a reason")
        self.run_pass()
        self.finished(9)
        self.issue(7)
        self.issue(8, labels=["in-progress"])
        # This folder's marker (the pass above wrote its id), then the label.
        self.fake.comments[8] = [{"user": {"login": APPROVER}, "created_at": self.fake.tick(),
                                  "body": candidates.owner_comment(rounds.folder_id(self.root), "issue")}]
        self.fake.labeled(8, "in-progress", APPROVER, self.fake.tick())
        self.gh_server.requests.clear()
        before = sorted(p.name for p in self.root.rglob("*"))
        code, out, err = self.itm("autopilot", "pass", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.writes(), [])
        self.assertOnlyReads()
        self.assertFalse((self.out / "7.count").exists())
        self.assertEqual(sorted(p.name for p in self.root.rglob("*") if p.name not in ("pass-autopilot.lock", "locks")),
                         [name for name in before if name != "locks"])
        self.assertIn("would launch demo#7", out)
        self.assertIn("would close demo#9", out)
        self.assertIn("would mark demo#8 needs-person", out)


class CommandsTest(PassCase):
    def test_pause_and_resume(self):
        code, out, err = self.itm("autopilot", "pause", "--reason", "a holiday")
        self.assertEqual(code, 0, err)
        self.assertIn("a holiday", rounds.paused(self.root))
        code, out, err = self.itm("autopilot", "resume")
        self.assertEqual(code, 0, err)
        self.assertIsNone(rounds.paused(self.root))

    def test_stop_cuts_and_the_next_pass_marks_needs_person(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        code, out, err = self.itm("autopilot", "stop")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.out / "7.interrupted").exists())
        self.assertTrue(rounds.paused(self.root))
        self.run_pass()
        self.assertEqual(self.labels(7), ["needs-person"])
        self.assertIn("itm autopilot stop", self.comments[-1][1])

    def test_plan_publishes_and_keeps_the_zone(self):
        self.issue(7)
        self.agent_does(7, "work")
        self.run_pass()
        self.started(7)
        body = self.body_file("Plan.\n\n## Zone\n\n- `src/app`\n")
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@8"}):
            code, out, err = self.itm("autopilot", "plan", "7", "--body-file", body)
        self.assertEqual(code, 1)
        self.assertIn("demo@8", err)
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            code, out, err = self.itm("autopilot", "plan", "7", "--body-file", body)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.comments[-1], (7, "Plan.\n\n## Zone\n\n- `src/app`"))
        self.assertEqual(self.record(7)["zone"], ["src/app"])
        # Another issue in the same zone waits while it runs.
        self.issue(8, body="## Zone\n\n- `src/app/x.py`\n")
        self.agent_does(8, "work")
        self.run_pass()
        self.assertFalse((self.out / "8.count").exists())

    def test_plan_without_a_running_session(self):
        self.issue(7)
        body = self.body_file("Plan.")
        code, out, err = self.itm("autopilot", "plan", "7", "--body-file", body)
        self.assertEqual(code, 1)
        self.assertIn("no autopilot session running", err)
        self.assertEqual(self.comments, [])

    def test_summary(self):
        rounds._append(rounds.history_file(self.root), {
            "at": int(time.time()), "repo": "%s/demo" % OWNER, "number": 7, "end": "merged", "minutes": 30,
            "cost_usd": 1.5, "tokens": 10, "title": "Seven"})
        rounds._append(rounds.history_file(self.root), {
            "at": int(time.time()), "repo": "%s/demo" % OWNER, "number": 8, "end": "needs-person",
            "reason": "a decision", "minutes": 5, "cost_usd": 0.5, "tokens": 5})
        rounds._append(rounds.history_file(self.root), {
            "at": int(time.time()) - 30 * 86400, "repo": "%s/demo" % OWNER, "number": 3, "end": "merged"})
        lines = []
        autopilot_summary.summary(self.root, 7, out=lines.append)
        self.assertIn("2 sessions ended, 1 merged, 1 needing a person, 0 resumed; cost reported USD 2.00", lines[0])
        self.assertTrue(any("1x a decision" in line for line in lines))
        self.assertFalse(any("#3" in line for line in lines))

    def test_summary_of_catching_up(self):
        now = int(time.time())
        for number, caught in ((7, {"sync_main": 2, "minutes": 12.0, "tokens": 300, "session_minutes": 40.0,
                                    "session_tokens": 1000}),
                               (8, {"sync_main": 0, "minutes": None, "tokens": None, "session_minutes": 10.0,
                                    "session_tokens": 1000}),
                               (9, None), (10, {"sync_main": "two", "session_minutes": 1.0, "session_tokens": 1})):
            rounds._append(rounds.history_file(self.root), {
                "at": now, "repo": "%s/demo" % OWNER, "number": number, "end": "merged", "minutes": 40,
                "catch_up": caught})
        lines = []
        autopilot_summary.summary(self.root, 7, out=lines.append)
        line = dict((number, next(line for line in lines if "demo#%d " % number in line)) for number in (7, 8, 9, 10))
        self.assertIn("[2 sync-main; after ready 12.0 min (30%), 300 tokens (30%)]", line[7])
        self.assertIn("[0 sync-main; never ready]", line[8])
        self.assertNotIn("sync-main", line[9])
        self.assertNotIn("sync-main", line[10], "a value it does not understand is left out")
        self.assertIn("Catching up with the default branch, 2 sessions read: 2 sync-main in 1 of them; after the "
                      "pull request was ready, 12.0 min (24%) and 300 tokens (15%).", lines)

    def test_the_line_of_doctor(self):
        text, attention = rounds.doctor_line(self.root)
        self.assertIn("no pass has run yet", text)
        self.issue(7, labels=["needs-person"])
        self.run_pass()
        text, attention = rounds.doctor_line(self.root)
        self.assertTrue(attention)
        self.assertIn("demo#7", text)
        rounds.pause(self.root, "testing")
        text, attention = rounds.doctor_line(self.root)
        self.assertIn("paused", text)
        code, out, err = self.itm("doctor")
        self.assertIn("autopilot: paused", out)


class TaskInSessionTest(PassCase):
    def test_the_session_reads_its_task_with_in_progress(self):
        self.issue(7, labels=["in-progress"])
        code, out, err = self.itm("autopilot", "task", "7")
        self.assertEqual(code, 1)
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            code, out, err = self.itm("autopilot", "task", "7")
        self.assertEqual(code, 0, err)
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@8"}):
            code, out, err = self.itm("autopilot", "task", "7")
        self.assertEqual(code, 1)

    def test_every_command_in_a_session_says_the_time_left(self):
        """#157: the session can read how much is left at any moment."""
        self.issue(7, labels=["in-progress"])
        started = int(time.time()) - 75 * 60
        write(rounds.record_file(self.root, "demo@7"), json.dumps({
            "repo": "%s/demo" % OWNER, "name": "demo@7", "number": 7, "kind": "issue", "session_id": "x",
            "started": started}))
        code, out, err = self.itm("autopilot", "task", "7")
        self.assertNotIn("autopilot session", err, "outside a session, nothing")
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            code, out, err = self.itm("autopilot", "task", "7")
            self.assertEqual(code, 0, err)
            self.assertRegex(err, r"autopilot session demo@7: (44|45) min left of 2 hours \(cut at %s\)"
                             % rounds._clock(started + 2 * 3600))
            self.assertNotIn("autopilot session", out, "on stderr: the output of the command stays its own")
            code, out, err = self.itm("autopilot", "permission")
            self.assertNotIn("autopilot session", err, "the permission hook of the agent says nothing extra")
            line = rounds.time_left(self.root, "demo@7")
            self.edit_record(7, started=int(time.time()) - 3 * 3600)
            self.assertIn("past its limit of 2 hours", rounds.time_left(self.root, "demo@7"))
            self.edit_record(7, started=int(time.time()) - 30)
            self.assertIn("1 h 59 min left", rounds.time_left(self.root, "demo@7") or "")
            write(self.root / "itm.env", "ITM_AUTOPILOT_HOURS=lots\n")
            self.assertIsNone(rounds.time_left(self.root, "demo@7"), "a setting it cannot read: no line")
        self.assertIn("min left", line)
        self.assertIsNone(rounds.time_left(self.root, "demo@9"), "no record of that session: no line")

    def test_the_task_of_a_revert_asks_for_the_retro(self):
        self.fake.pull(20, labels=["revert"])
        self.fake.labeled(20, "revert", APPROVER)
        code, out, err = self.itm("autopilot", "task", "20")
        self.assertEqual(code, 0, err)
        self.assertIn("Revert the merged pull request #20", out)
        self.assertIn("`## Retro`", out)
        self.assertIn("with its level: code, check, verification, prose or review", out)


class MergeModeTest(PassCase):
    def test_merge_refuses_in_a_session_of_a_repo_in_mode_pr(self):
        self.catalog("demo\t%s\tpr\t1\n" % APPROVER)
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            with self.assertRaises(ItmError) as refused:
                merge_command.require_merge_mode(self.root)
        self.assertIn("mode pr", str(refused.exception))

    def test_merge_runs_in_mode_merge(self):
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            merge_command.require_merge_mode(self.root)

    def test_a_repo_that_is_not_in_the_catalog(self):
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "other@7"}):
            with self.assertRaises(ItmError):
                merge_command.require_merge_mode(self.root)

    def test_outside_a_session_nothing_changes(self):
        self.catalog("demo\t%s\tpr\t1\n" % APPROVER)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ITM_AUTOPILOT_SESSION", None)
            merge_command.require_merge_mode(self.root)

    def test_itm_merge_stops_before_reading_anything(self):
        self.catalog("demo\t%s\tpr\t1\n" % APPROVER)
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            code, out, err = self.itm("merge", "demo@7", "5")
        self.assertEqual(code, 1)
        self.assertIn("mode pr", err)
        self.assertEqual(self.gh_server.requests, [])


class ClaudeActivityTest(unittest.TestCase):
    """The activity of a Claude Code session, from its transcript."""

    def setUp(self):
        import tempfile
        import shutil
        self.tmp = tempfile.mkdtemp(prefix="itm-claude-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.session = "0b9a2f4e-1c3d-4e5f-8a7b-6c5d4e3f2a1b"
        self.transcript = os.path.join(self.tmp, "projects", "-work", self.session + ".jsonl")
        os.makedirs(os.path.dirname(self.transcript))
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.tmp})
        patcher.start()
        self.addCleanup(patcher.stop)

    def lines(self, *entries):
        write(self.transcript, "".join(json.dumps(entry) + "\n" for entry in entries))

    def test_without_a_transcript(self):
        self.assertIsNone(agents.ClaudeCode().activity(self.session))

    def test_a_turn_that_ended(self):
        self.lines({"type": "user", "message": {"role": "user"}},
                   {"type": "assistant", "message": {"stop_reason": "end_turn"}},
                   {"type": "system", "subtype": "turn_duration"})
        ended, last = agents.ClaudeCode().activity(self.session)
        self.assertTrue(ended)
        self.assertAlmostEqual(last, os.stat(self.transcript).st_mtime)

    def test_a_turn_still_running(self):
        self.lines({"type": "assistant", "message": {"stop_reason": "tool_use"}},
                   {"type": "user", "message": {"role": "user"}})
        self.assertFalse(agents.ClaudeCode().activity(self.session)[0])


if __name__ == "__main__":
    unittest.main()
