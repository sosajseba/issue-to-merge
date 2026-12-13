"""The launchers of the autopilot and the processes they start: a fake agent
(a Python script) is launched, found and cut, headless on the three systems
and in tmux on Linux and macOS; a reused pid is not the session; an argument
with quotes, spaces and line breaks reaches the agent as it is."""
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

from issue_to_merge import base, launchers, processes
from issue_to_merge.base import ItmError
from tests.helpers import run_itm, write

# The fake agent: writes its arguments, its marker and its pid, says hello
# on its output, and waits. A Ctrl+C (SIGINT, or SIGBREAK on Windows) is
# written down before it ends; with --stubborn it ignores it, and only the
# cut of the tree ends it. With --typed it writes down the first line typed
# to it.
FAKE_AGENT = r'''
import json, os, signal, sys, time
out = os.environ["FAKE_AGENT_OUT"]
stubborn = "--stubborn" in sys.argv

def interrupted(signum, frame):
    with open(os.path.join(out, "interrupted"), "w") as handle:
        handle.write(str(signum))
    if not stubborn:
        sys.exit(0)

for name in ("SIGINT", "SIGBREAK"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), interrupted)
with open(os.path.join(out, "args.json.tmp"), "w", encoding="utf-8") as handle:
    json.dump({"argv": sys.argv[1:], "session": os.environ.get("ITM_AUTOPILOT_SESSION"),
               "cwd": os.getcwd(), "pid": os.getpid()}, handle)
os.replace(os.path.join(out, "args.json.tmp"), os.path.join(out, "args.json"))
print("hello from the fake agent", flush=True)
if "--typed" in sys.argv:
    typed = sys.stdin.readline()
    with open(os.path.join(out, "typed.tmp"), "w", encoding="utf-8") as handle:
        handle.write(typed)
    os.replace(os.path.join(out, "typed.tmp"), os.path.join(out, "typed"))
for _ in range(600):
    time.sleep(0.1)
'''

ODD = ["plain", 'with "double" quotes', "with 'single' quotes", "with  spaces", "line\nbreak",
       "", "back\\slash\\", 'ends with \\"', "tab\there", "ñandü"]


# The fake terminal application of the command launcher: `open <state>
# <title> <folder> <argv...>` starts the command apart and answers JSON with
# the handle of its window (a file in <state>); `alive`, `close` and `read`
# take the handle, and `send` the handle and the text; `ready` answers JSON with whether its runtime is reachable
# (not while a file unreachable is in <state>); `show` takes the handle and,
# like Orca, exits with 0 for a window already closed and answers JSON with
# whether it is connected (text, not JSON, while a file not-json is in
# <state>). Every call is written down as it arrived. A file fail-<action> in <state> makes that action exit with 3.
FAKE_TERMINAL = r"""
import json, os, subprocess, sys
action, state = sys.argv[1], sys.argv[2]
rest = sys.argv[3:]
with open(os.path.join(state, "calls.jsonl"), "a", encoding="utf-8") as handle:
    handle.write(json.dumps([action] + rest) + "\n")
if os.path.exists(os.path.join(state, "fail-" + action)):
    sys.stderr.write("the fake terminal refuses to %s\n" % action)
    sys.exit(3)
if action == "open":
    title, folder, argv = rest[0], rest[1], rest[2:]
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" \
        else {"start_new_session": True}
    with open(os.path.join(state, "output-" + title.replace("@", "-")), "wb") as output:
        process = subprocess.Popen(argv, cwd=folder, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.STDOUT, **options)
    handle = "w%d" % process.pid
    open(os.path.join(state, handle), "w").close()
    print(json.dumps({"ok": True, "result": {"terminal": {"handle": handle, "title": title}}}))
elif action == "alive":
    sys.exit(0 if os.path.exists(os.path.join(state, rest[0])) else 1)
elif action == "show":
    if os.path.exists(os.path.join(state, "not-json")):
        print("connected")
    else:
        print(json.dumps({"ok": True, "result": {"terminal": {
            "connected": os.path.exists(os.path.join(state, rest[0]))}}}))
elif action == "close":
    os.remove(os.path.join(state, rest[0]))
elif action == "ready":
    reachable = not os.path.exists(os.path.join(state, "unreachable"))
    print(json.dumps({"ok": True, "result": {"runtime": {"reachable": reachable}}}))
elif action == "read":
    # Its bytes as they are, with the line ends of this system.
    with open(os.path.join(state, "screen"), "rb") as handle:
        sys.stdout.buffer.write(handle.read().replace(b"\n", os.linesep.encode("ascii")))
"""


def command_launcher(folder, extra=None):
    """The fake terminal in `folder` and the lines of itm.env that make it the
    launcher: (the lines, its state folder)."""
    folder = Path(folder)
    terminal, state = folder / "terminal.py", folder / "terminal-state"
    state.mkdir(parents=True, exist_ok=True)
    write(terminal, FAKE_TERMINAL)
    base = [sys.executable, str(terminal)]
    templates = {"OPEN": base + ["open", str(state), "{title}", "{folder}", "{argv}"],
                 "ALIVE": base + ["alive", str(state), "{handle}"],
                 "CLOSE": base + ["close", str(state), "{handle}"],
                 "READ": base + ["read", str(state), "{handle}"],
                 "SEND": base + ["send", str(state), "{handle}", "{text}"]}
    templates.update(extra or {})
    lines = ["ITM_AUTOPILOT_LAUNCHER=command", "ITM_AUTOPILOT_COMMAND_HANDLE=result.terminal.handle"]
    lines += ["ITM_AUTOPILOT_COMMAND_%s=%s" % (key, json.dumps(value)) for key, value in templates.items()
              if value is not None]
    return "\n".join(lines) + "\n", state


def calls(state):
    path = Path(state) / "calls.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def wait_for(check, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return check()


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-launch-"))
        self.root = self.tmp / "work"
        write(self.root / "itm.env", "")
        self.out = self.tmp / "out"
        self.out.mkdir()
        self.agent = self.tmp / "agent.py"
        write(self.agent, FAKE_AGENT)
        self.copy = self.tmp / "copy"
        self.copy.mkdir()
        self.started = []

    def tearDown(self):
        for session in self.started:
            if launchers.alive(session):
                processes.kill_tree(session["pid"])
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def launch(self, name, extra, launcher):
        session = launchers.launch(self.root, name, [sys.executable, str(self.agent)] + extra,
                                   env={"FAKE_AGENT_OUT": str(self.out)}, cwd=str(self.copy), launcher=launcher)
        self.started.append(session)
        return session

    def seen(self):
        path = self.out / "args.json"
        self.assertTrue(wait_for(path.is_file), "the fake agent did not start")
        return json.loads(path.read_text(encoding="utf-8"))

    def launched_found_and_cut(self, launcher):
        session = self.launch("demo@7", ODD, launcher)
        seen = self.seen()
        self.assertEqual(seen["argv"], ODD)
        self.assertEqual(seen["session"], "demo@7")
        self.assertEqual(os.path.normcase(os.path.realpath(seen["cwd"])),
                         os.path.normcase(os.path.realpath(str(self.copy))))
        self.assertTrue(launchers.alive(session))
        self.assertTrue(launchers.alive(launchers.load(self.root, "demo@7")))
        with self.assertRaises(ItmError):
            self.launch("demo@7", [], launcher)
        self.assertIs(launchers.close(session, grace=20), True)
        self.assertTrue((self.out / "interrupted").is_file(), "the Ctrl+C did not reach the agent")
        self.assertFalse(launchers.alive(session))
        self.assertTrue(wait_for(lambda: processes.fingerprint(seen["pid"]) is None, 10))
        exit_file = launchers.session_dir(self.root, "demo@7") / "exit.json"
        self.assertTrue(wait_for(exit_file.is_file, 10))

    def stubborn_is_cut(self, launcher):
        session = self.launch("demo@8", ["--stubborn"], launcher)
        agent_pid = self.seen()["pid"]
        agent_mark = processes.fingerprint(agent_pid)
        self.assertIsNotNone(agent_mark)
        self.assertIs(launchers.close(session, grace=1), False)
        self.assertTrue(wait_for(lambda: (self.out / "interrupted").is_file(), 5))
        self.assertFalse(launchers.alive(session))
        self.assertTrue(wait_for(lambda: not processes.alive(agent_pid, agent_mark), 10),
                        "the agent outlived the cut of the tree")


class HeadlessTest(Folder):
    def test_launched_found_and_cut(self):
        self.launched_found_and_cut("headless")

    def test_a_stubborn_agent_is_cut_with_its_tree(self):
        self.stubborn_is_cut("headless")

    def test_logs_show_the_output(self):
        session = self.launch("demo@9", [], "headless")
        self.seen()
        log = launchers.log_path(self.root, "demo@9")
        self.assertTrue(wait_for(lambda: "hello" in log.read_text(encoding="utf-8", errors="replace")))
        code, out, err = run_itm("autopilot", "logs", "demo@9", cwd=str(self.root))
        self.assertEqual(code, 0, err)
        self.assertIn("hello from the fake agent", out)
        code, out, err = run_itm("autopilot", "logs", "9", cwd=str(self.root))
        self.assertEqual(code, 0, err)
        self.assertIn("hello from the fake agent", out)
        self.assertFalse(launchers.send(session, "nobody can write here"), "a headless session has no window")
        launchers.close(session, grace=20)
        # --follow ends when the session ends.
        code, out, err = run_itm("autopilot", "logs", "demo@9", "--follow", cwd=str(self.root))
        self.assertEqual(code, 0, err)
        self.assertIn("hello from the fake agent", out)


@unittest.skipIf(os.name == "nt", "tmux does not run on Windows")
class TmuxTest(Folder):
    def setUp(self):
        if not shutil.which("tmux"):
            if os.environ.get("ITM_TEST_TMUX"):
                self.fail("ITM_TEST_TMUX is set and tmux is not installed")
            self.skipTest("tmux is not installed")
        super().setUp()
        # A tmux server of its own, never the one of the person.
        self.socket_dir = Path(tempfile.mkdtemp(prefix="itm-tmux-", dir="/tmp"))
        patcher = mock.patch.dict(os.environ, {"TMUX_TMPDIR": str(self.socket_dir)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("TMUX", None)

    def tearDown(self):
        subprocess.run(["tmux", "kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        super().tearDown()
        shutil.rmtree(str(self.socket_dir), ignore_errors=True)

    def test_launched_found_and_cut(self):
        self.launched_found_and_cut("tmux")
        windows = subprocess.run(["tmux", "list-windows", "-a", "-F", "#{window_name}"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL).stdout.decode()
        self.assertNotIn("demo@7", windows)

    def test_a_stubborn_agent_is_cut_with_its_tree(self):
        self.stubborn_is_cut("tmux")

    def test_two_sessions_in_two_windows(self):
        first = self.launch("demo@1", [], "tmux")
        second = self.launch("other@2", [], "tmux")
        self.assertNotEqual(first["target"], second["target"])
        self.assertTrue(wait_for(lambda: launchers.alive(first) and launchers.alive(second)))
        launchers.close(first, grace=20)
        # The other one keeps the server alive: the window of the first one
        # is gone, the one of the second is not.
        windows = subprocess.run(["tmux", "list-windows", "-a", "-F", "#{window_id}"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL).stdout.decode().split()
        self.assertNotIn(first["target"], windows)
        self.assertIn(second["target"], windows)
        launchers.close(second, grace=20)
        self.assertFalse(launchers.alive(first) or launchers.alive(second))

    def test_a_window_id_of_another_server_is_not_touched(self):
        # The session kept @N, its server ended, and a new server gave the
        # same id to another window: neither the Ctrl+C nor the close reach it.
        other = self.launch("other@5", [], "tmux")
        self.assertTrue(wait_for(lambda: launchers.alive(other)))
        old = {"name": "demo@4", "launcher": "tmux", "pid": other["pid"] + 100000,
               "fingerprint": "gone", "target": other["target"]}
        self.assertIsNone(launchers.close(old, grace=1))
        self.assertTrue(launchers.alive(other))
        launchers.close(other, grace=20)

    def test_a_line_is_written_to_the_session(self):
        session = self.launch("demo@6", ["--typed"], "tmux")
        self.assertTrue(wait_for(lambda: (self.out / "args.json").is_file()))
        self.assertTrue(launchers.send(session, "the autopilot:  cut in\n20 min"))
        typed = self.out / "typed"
        self.assertTrue(wait_for(typed.is_file), "the line did not reach the agent")
        self.assertEqual(typed.read_text(encoding="utf-8").strip(), "the autopilot: cut in 20 min",
                         "one line, as typed, and Enter")
        with self.assertRaises(ItmError, msg="a window tmux does not find now is tried again"):
            launchers.send(dict(session, target="@99999"), "elsewhere")
        launchers.close(session, grace=20)
        self.assertFalse(launchers.send(session, "too late"), "a session that ended is not written to")

    def test_logs_point_to_tmux(self):
        session = self.launch("demo@3", [], "tmux")
        code, out, err = run_itm("autopilot", "logs", "demo@3", cwd=str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("tmux attach -t itm-autopilot", err)
        launchers.close(session, grace=20)


class CommandLauncherTest(Folder):
    def setUp(self):
        super().setUp()
        text, self.state = command_launcher(self.tmp)
        write(self.root / "itm.env", text)

    def test_launched_found_and_cut(self):
        self.launched_found_and_cut("command")
        opened = [c for c in calls(self.state) if c[0] == "open"]
        self.assertEqual(len(opened), 1, "a session that runs is not opened twice")
        self.assertEqual(opened[0][1:3], ["demo@7", str(self.root)])
        self.assertEqual(opened[0][3:], launchers._run_argv("demo@7"), "{argv} goes as separate arguments")
        handle = launchers.load(self.root, "demo@7")["target"]
        self.assertIn(["close", handle], calls(self.state), "its window is closed")
        self.assertFalse((self.state / handle).exists())

    def test_a_stubborn_agent_is_cut_with_its_tree(self):
        self.stubborn_is_cut("command")

    def test_a_line_is_written_through_the_send_template(self):
        session = self.launch("demo@8", [], "command")
        self.seen()
        self.assertTrue(launchers.send(session, "cut in 20 min; finish with \"needs-person\""))
        self.assertIn(["send", session["target"], 'cut in 20 min; finish with "needs-person"'], calls(self.state),
                      "{text} is one argument, as it is")
        (self.state / "fail-send").touch()
        with self.assertRaises(ItmError) as caught:
            launchers.send(session, "again")
        self.assertIn("ITM_AUTOPILOT_COMMAND_SEND exited with 3", str(caught.exception))
        del session["templates"]["send"]
        self.assertFalse(launchers.send(session, "without the template"))
        launchers.close(session, grace=20)

    def test_a_window_gone_before_the_end_is_not_closed_again(self):
        session = self.launch("demo@9", [], "command")
        self.seen()
        (self.state / session["target"]).unlink()
        self.assertIs(launchers.close(launchers.load(self.root, "demo@9"), grace=20), True)
        self.assertNotIn("close", [c[0] for c in calls(self.state)])

    def test_an_open_that_fails_leaves_it_not_launched_with_the_reason(self):
        (self.state / "fail-open").touch()
        with self.assertRaises(ItmError) as caught:
            self.launch("demo@7", [], "command")
        self.assertIn("ITM_AUTOPILOT_COMMAND_OPEN exited with 3", str(caught.exception))
        self.assertIn("the fake terminal refuses to open", str(caught.exception))
        self.assertIsNone(launchers.load(self.root, "demo@7"))
        self.assertFalse((self.out / "args.json").exists())

    def test_a_launch_that_fails_after_opening_never_starts_the_agent(self):
        text, _ = command_launcher(self.tmp)
        write(self.root / "itm.env", text.replace("result.terminal.handle", "result.terminal.missing"))
        with self.assertRaises(ItmError) as caught:
            self.launch("demo@7", [], "command")
        self.assertIn("result.terminal.missing", str(caught.exception))
        self.assertIsNone(launchers.load(self.root, "demo@7"))
        run = launchers.session_dir(self.root, "demo@7") / "run.json"
        self.assertTrue(wait_for(run.is_file), "the wrapper did not start")
        data = json.loads(run.read_text(encoding="utf-8"))
        self.assertTrue(wait_for(lambda: not processes.alive(data["pid"], data["fingerprint"])),
                        "the wrapper of a failed launch did not end")
        self.assertFalse((self.out / "args.json").exists(), "the agent of a failed launch was started")

    def test_an_empty_handle_leaves_it_not_launched(self):
        text, _ = command_launcher(self.tmp, {"OPEN": [sys.executable, "-c", "print('  ')"]})
        write(self.root / "itm.env", text.replace("ITM_AUTOPILOT_COMMAND_HANDLE=result.terminal.handle\n", ""))
        with self.assertRaises(ItmError) as caught:
            self.launch("demo@7", [], "command")
        self.assertIn("did not answer a handle", str(caught.exception))
        self.assertEqual(calls(self.state), [], "no template runs with an empty handle")
        for bad in ("", "a\nb", "--all"):
            with self.assertRaises(ItmError):
                launchers._checked_handle(bad)

    def test_a_late_wrapper_of_an_earlier_launch_does_not_start_its_agent(self):
        session = self.launch("demo@7", [], "command")
        self.seen()
        launchers.close(launchers.load(self.root, "demo@7"), grace=20)
        (self.out / "args.json").unlink()
        # A session.json of another launch: the wrapper of this command.json
        # waits for its own token and never starts the agent.
        launchers._write_json(launchers.session_dir(self.root, "demo@7") / "session.json",
                              dict(session, launch="0" * 32))
        with mock.patch.object(launchers, "START_LIMIT", 2), self.assertRaises(ItmError) as caught:
            launchers.run_session(self.root, "demo@7")
        self.assertIn("did not finish", str(caught.exception))
        time.sleep(1)
        self.assertFalse((self.out / "args.json").exists(), "a late wrapper started the agent")

    def test_no_template_runs_through_a_shell(self):
        odd = ["$(echo pwned)", "; echo pwned", "a | b", "`echo pwned`", "%PATH%", "with space"]
        text, _ = command_launcher(self.tmp, {"ALIVE": [sys.executable, str(self.tmp / "terminal.py"), "alive",
                                                        str(self.state), "{handle}"] + odd})
        write(self.root / "itm.env", text)
        session = self.launch("demo@7", [], "command")
        self.seen()
        launchers.close(launchers.load(self.root, "demo@7"), grace=20)
        alive_calls = [c for c in calls(self.state) if c[0] == "alive"]
        self.assertTrue(alive_calls)
        self.assertEqual(alive_calls[0], ["alive", session["target"]] + odd)

    def test_the_alive_key_goes_with_the_session(self):
        text, _ = command_launcher(self.tmp, {"ALIVE": [sys.executable, str(self.tmp / "terminal.py"), "show",
                                                        str(self.state), "{handle}"]})
        write(self.root / "itm.env", text + "ITM_AUTOPILOT_COMMAND_ALIVE_KEY=result.terminal.connected\n")
        session = self.launch("demo@7", [], "command")
        self.seen()
        kept = launchers.load(self.root, "demo@7")
        self.assertEqual(kept["alive_key"], "result.terminal.connected")
        self.assertIs(launchers.window_open(kept), True)
        launchers.close(kept, grace=20)
        self.assertIn(["close", session["target"]], calls(self.state))
        self.assertIs(launchers.window_open(kept), False)

    def test_the_screen_is_read_through_its_template(self):
        session = self.launch("demo@7", [], "command")
        write(self.state / "screen", "Do you want to proceed?\n")
        self.assertEqual(launchers.read_screen(session), "Do you want to proceed?\n")
        (self.state / "fail-read").touch()
        with self.assertRaises(ItmError) as caught:
            launchers.read_screen(session)
        self.assertIn("ITM_AUTOPILOT_COMMAND_READ exited with 3", str(caught.exception))

    def test_without_a_read_template_there_is_no_screen(self):
        text, _ = command_launcher(self.tmp, {"READ": None})
        write(self.root / "itm.env", text)
        self.assertIsNone(launchers.read_screen(self.launch("demo@7", [], "command")))

    def test_logs_point_to_the_window(self):
        self.launch("demo@7", [], "command")
        code, out, err = run_itm("autopilot", "logs", "demo@7", cwd=str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("its window of the terminal", err)


class CommandKillTest(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "process groups are of Linux and macOS")
    def test_a_wrapper_that_does_not_lead_its_group_is_cut_alone(self):
        # Started in the group of this test, as a terminal could start the
        # wrapper in a group of its own: only it is cut, not the group.
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(process.kill)
        mark = processes.fingerprint(process.pid)
        self.assertTrue(wait_for(lambda: processes.fingerprint(process.pid) is not None))
        launchers._kill({"pid": process.pid, "fingerprint": processes.fingerprint(process.pid)})
        self.assertIsNotNone(process.wait(timeout=30))
        self.assertIsNotNone(mark)


class CommandTemplatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-launch-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.text, _ = command_launcher(self.tmp)

    def refused(self, text, *expected):
        write(self.tmp / "itm.env", text)
        with self.assertRaises(ItmError) as caught:
            launchers.choose(self.tmp)
        for piece in expected:
            self.assertIn(piece, str(caught.exception))

    def test_chosen_with_its_templates(self):
        write(self.tmp / "itm.env", self.text)
        self.assertEqual(launchers.choose(self.tmp), "command")
        self.assertEqual(sorted(launchers.templates(self.tmp)), ["alive", "close", "open", "read", "send"])

    def test_a_missing_template_is_refused(self):
        for which in ("OPEN", "ALIVE", "CLOSE"):
            lines = [line for line in self.text.splitlines() if not line.startswith("ITM_AUTOPILOT_COMMAND_%s=" % which)]
            self.refused("\n".join(lines) + "\n", "ITM_AUTOPILOT_COMMAND_%s is missing" % which)

    def test_templates_not_understood_are_refused(self):
        for value, expected in (('not json', "not a JSON list"), ('"python"', "not a JSON list"), ("[]", "not a JSON list"),
                                ('["x", 1]', "not a JSON list"), ('["{title}"]', "the program"),
                                ('["x", "{handle}"]', "uses {handle}"), ('["x", "{nope}"]', "uses {nope}"),
                                ('["x", "--args={argv}"]', "{argv} is a whole argument")):
            self.refused(self.text + "ITM_AUTOPILOT_COMMAND_OPEN=%s\n" % value, "ITM_AUTOPILOT_COMMAND_OPEN", expected)
        self.refused(self.text + 'ITM_AUTOPILOT_COMMAND_CLOSE=["x", "{text}"]\n', "ITM_AUTOPILOT_COMMAND_CLOSE",
                     "uses {text}")
        self.refused(self.text + 'ITM_AUTOPILOT_COMMAND_SEND=["x", "{argv}"]\n', "ITM_AUTOPILOT_COMMAND_SEND",
                     "uses {argv}")

    def test_the_command_placeholder_is_one_line_for_a_shell(self):
        argv = ["/usr/bin/python3", "with space", "it's", "$(x)"]
        line = launchers._command_line(argv)
        if os.name == "nt":
            self.assertEqual(line, subprocess.list2cmdline(argv))
        else:
            import shlex
            self.assertEqual(shlex.split(line), argv)
        filled = launchers._fill(["term", "--title", "itm {title}", "--run", "{command}", "{argv}"],
                                 {"title": "demo@7", "command": line, "argv": argv})
        self.assertEqual(filled, ["term", "--title", "itm demo@7", "--run", line] + argv)


class AliveKeyTest(unittest.TestCase):
    """ITM_AUTOPILOT_COMMAND_ALIVE_KEY: for an application whose alive
    template exits with 0 for a window already closed and says inside its
    JSON answer whether it is there."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-alive-key-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.state = self.tmp / "terminal-state"
        self.show = [sys.executable, str(self.tmp / "terminal.py"), "show", str(self.state), "{handle}"]

    def session(self, key="result.terminal.connected", there=True):
        """A session of the command launcher whose agent already ended, with
        its window kept (or closed by the person, without `there`)."""
        text, _ = command_launcher(self.tmp, {"ALIVE": self.show})
        write(self.tmp / "itm.env", text)
        if there:
            write(self.state / "w1", "")
        return {"name": "demo@7", "launcher": "command", "pid": None, "fingerprint": None, "target": "w1",
                "title": "demo@7", "folder": str(self.tmp), "argv": [], "templates": launchers.templates(self.tmp),
                "alive_key": key}

    def closes(self):
        return [c for c in calls(self.state) if c[0] == "close"]

    def test_false_is_a_closed_window_and_no_close_runs(self):
        session = self.session(there=False)
        self.assertIs(launchers.window_open(session), False)
        self.assertIsNone(launchers.release(session), "a window already closed is done")
        self.assertEqual(self.closes(), [])

    def test_true_is_an_open_window_and_it_is_closed(self):
        session = self.session()
        self.assertIs(launchers.window_open(session), True)
        self.assertIsNone(launchers.release(session))
        self.assertEqual(self.closes(), [["close", "w1"]])
        self.assertIs(launchers.window_open(session), False)

    def test_a_missing_key_or_an_answer_that_is_not_json_is_a_closed_window(self):
        self.assertIs(launchers.window_open(self.session(key="result.terminal.missing")), False)
        session = self.session()
        write(self.state / "not-json", "")
        self.assertIs(launchers.window_open(session), False)
        self.assertIsNone(launchers.release(session))
        self.assertEqual(self.closes(), [])

    def test_a_template_that_fails_is_a_closed_window_too(self):
        session = self.session()
        write(self.state / "fail-show", "")
        self.assertIs(launchers.window_open(session), False)
        answer = json.dumps({"result": {"terminal": {"connected": True}}})
        session["templates"] = {"alive": [sys.executable, "-c", "print(%r); raise SystemExit(1)" % answer]}
        self.assertIs(launchers.window_open(session), False, "true, but with an exit code that is not 0")

    def test_without_the_key_the_exit_code_decides(self):
        session = self.session(key="", there=False)
        self.assertIs(launchers.window_open(session), True, "the exit code alone, as before")
        del session["alive_key"]
        self.assertIs(launchers.window_open(session), True, "a session launched before the key")

    def test_the_key_comes_from_the_configuration(self):
        self.session()
        self.assertEqual(launchers.alive_key(self.tmp), "")
        with open(str(self.tmp / "itm.env"), "a", encoding="utf-8") as env:
            env.write("ITM_AUTOPILOT_COMMAND_ALIVE_KEY= result.terminal.connected \n")
        self.assertEqual(launchers.alive_key(self.tmp), "result.terminal.connected")


class ReadyTemplateTest(unittest.TestCase):
    """ITM_AUTOPILOT_COMMAND_READY: whether the terminal application can open
    windows now. Only the command launcher has it, and it is optional."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-ready-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.state = self.tmp / "terminal-state"
        self.ready = [sys.executable, str(self.tmp / "terminal.py"), "ready", str(self.state)]

    def configure(self, ready, key=None):
        text, _ = command_launcher(self.tmp, {"READY": ready})
        write(self.tmp / "itm.env", text + ("ITM_AUTOPILOT_COMMAND_READY_KEY=%s\n" % key if key else ""))

    def test_without_the_template_it_is_always_ready(self):
        self.configure(None)
        self.assertIsNone(launchers.not_ready(self.tmp))
        self.assertNotIn("ready", launchers.templates(self.tmp))
        self.assertEqual(calls(self.state), [])

    def test_another_launcher_never_runs_it(self):
        self.configure(self.ready)
        (self.state / "fail-ready").touch()
        self.assertIsNone(launchers.not_ready(self.tmp, "headless"))
        self.assertEqual(calls(self.state), [])

    def test_its_exit_code(self):
        self.configure(self.ready)
        self.assertIsNone(launchers.not_ready(self.tmp))
        self.assertEqual(calls(self.state), [["ready"]])
        (self.state / "fail-ready").touch()
        reason = launchers.not_ready(self.tmp)
        self.assertIn("ITM_AUTOPILOT_COMMAND_READY exited with 3", reason)
        self.assertIn("the fake terminal refuses to ready", reason)

    def test_a_key_of_its_json_answer(self):
        self.configure(self.ready, "result.runtime.reachable")
        self.assertIsNone(launchers.not_ready(self.tmp))
        (self.state / "unreachable").touch()
        self.assertIn("answered false at result.runtime.reachable", launchers.not_ready(self.tmp))
        self.configure(self.ready, "result.runtime.missing")
        (self.state / "unreachable").unlink()
        self.assertIn("answered null at result.runtime.missing", launchers.not_ready(self.tmp))
        self.configure([sys.executable, "-c", "print('ok')"], "result.runtime.reachable")
        self.assertIn("did not answer JSON", launchers.not_ready(self.tmp))

    def test_one_that_cannot_run_or_does_not_answer_in_time(self):
        self.configure([str(self.tmp / "no-such-program")])
        self.assertIn("ITM_AUTOPILOT_COMMAND_READY", launchers.not_ready(self.tmp))
        self.configure([sys.executable, "-c", "import time; time.sleep(5)"])
        with mock.patch.object(launchers, "READY_TIMEOUT", 1):
            self.assertIn("did not answer in 1 s", launchers.not_ready(self.tmp))

    def test_one_not_understood_fails_closed(self):
        self.configure(["x", "{handle}"])
        self.assertIn("ITM_AUTOPILOT_COMMAND_READY uses {handle}", launchers.not_ready(self.tmp))
        with self.assertRaises(ItmError):
            launchers.choose(self.tmp)


class FingerprintTest(unittest.TestCase):
    def test_this_process_has_a_stable_fingerprint(self):
        mark = processes.fingerprint(os.getpid())
        self.assertIsNotNone(mark)
        self.assertEqual(mark, processes.fingerprint(os.getpid()))
        self.assertTrue(processes.alive(os.getpid(), mark))

    def test_a_reused_pid_with_another_start_time_is_not_alive(self):
        # The pid exists, but the fingerprint kept is of another start: the
        # process that has the pid now is not the session.
        mark = processes.fingerprint(os.getpid())
        self.assertFalse(processes.alive(os.getpid(), mark + "0"))
        self.assertFalse(launchers.alive({"pid": os.getpid(), "fingerprint": "linux:other:1"}))
        self.assertFalse(processes.alive(os.getpid(), None))

    def test_two_processes_have_different_fingerprints(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            mark = processes.fingerprint(child.pid)
            self.assertIsNotNone(mark)
            self.assertNotEqual(mark, processes.fingerprint(os.getpid()))
        finally:
            child.kill()
            child.wait()
        self.assertIsNone(processes.fingerprint(child.pid))
        self.assertFalse(processes.alive(child.pid, mark))

    @unittest.skipIf(os.name == "nt", "zombies are of Linux and macOS")
    def test_a_zombie_is_not_alive(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        mark = None
        deadline = time.monotonic() + 10
        # Not waited for: it stays a zombie.
        while time.monotonic() < deadline:
            mark = processes.fingerprint(child.pid)
            if mark is None:
                break
            time.sleep(0.05)
        self.assertIsNone(mark)
        child.wait()

    def test_nonsense_has_no_fingerprint(self):
        for pid in (None, "x", 0, -1, 2 ** 40):
            self.assertIsNone(processes.fingerprint(pid))


class InterruptsRaiseTest(unittest.TestCase):
    """What itm test and itm mutate run inside: a SIGTERM, or the CTRL_BREAK
    of a cut on Windows, goes through their finally blocks as Ctrl+C does."""

    def test_the_cut_raises_keyboard_interrupt(self):
        import signal
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); from issue_to_merge import processes\n"
                "try:\n"
                "    with processes.interrupts_raise():\n"
                "        print('ready', flush=True)\n"
                "        for _ in range(600):\n"
                "            time.sleep(0.1)\n"
                "except KeyboardInterrupt:\n"
                "    print('restored', flush=True)\n"
                "    sys.exit(3)\n")
        child = subprocess.Popen([sys.executable, "-c", code, src], stdout=subprocess.PIPE, **processes.apart())
        try:
            self.assertEqual(child.stdout.readline().strip(), b"ready")
            if os.name == "nt":
                self.assertTrue(processes.interrupt(child.pid))
            else:
                os.kill(child.pid, signal.SIGTERM)
            out, _ = child.communicate(timeout=30)
        finally:
            if child.poll() is None:
                processes.kill_tree(child.pid)
                child.wait()
        self.assertEqual(child.returncode, 3)
        self.assertIn(b"restored", out)


class ChooseAndCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-launch-"))
        write(self.tmp / "itm.env", "")
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_headless_only_when_chosen(self):
        with mock.patch.object(launchers.shutil, "which", return_value=None):
            with self.assertRaises(ItmError) as caught:
                launchers.choose(self.tmp)
        self.assertIn("ITM_AUTOPILOT_LAUNCHER=headless", str(caught.exception))
        write(self.tmp / "itm.env", "ITM_AUTOPILOT_LAUNCHER=headless\n")
        self.assertEqual(launchers.choose(self.tmp), "headless")

    def test_the_environment_variable_does_not_choose(self):
        with mock.patch.object(launchers.shutil, "which", return_value=None), \
                mock.patch.dict(os.environ, {"ITM_AUTOPILOT_LAUNCHER": "headless"}):
            with self.assertRaises(ItmError):
                launchers.choose(self.tmp)

    @unittest.skipIf(os.name == "nt", "tmux does not run on Windows")
    def test_tmux_is_the_default_where_it_is_installed(self):
        with mock.patch.object(launchers.shutil, "which", return_value="/usr/bin/tmux"):
            self.assertEqual(launchers.choose(self.tmp), "tmux")

    def test_an_unknown_launcher_is_refused(self):
        write(self.tmp / "itm.env", "ITM_AUTOPILOT_LAUNCHER=screen\n")
        with self.assertRaises(ItmError):
            launchers.choose(self.tmp)

    def test_names(self):
        self.assertEqual(launchers.parse_name("demo@12"), ("demo", 12))
        for bad in ("demo", "demo@x", "../x@1", "a/b@1", "@1", "..@1", ""):
            with self.assertRaises(ItmError):
                launchers.parse_name(bad)

    def test_a_credential_is_not_written_to_the_command(self):
        with self.assertRaises(ItmError):
            launchers.write_command(self.tmp, "demo@1", ["agent"], env={"GITHUB_TOKEN": "fake"})
        self.assertFalse((launchers.session_dir(self.tmp, "demo@1") / "command.json").exists())

    def test_run_by_hand_without_a_command_is_refused(self):
        code, out, err = run_itm("autopilot", "_run", "demo@1", cwd=str(self.tmp))
        self.assertEqual(code, 1)
        self.assertIn("has no command", err)

    def test_a_command_not_understood_is_refused(self):
        write(launchers.session_dir(self.tmp, "demo@1") / "command.json", '{"argv": "agent --x"}')
        code, out, err = run_itm("autopilot", "_run", "demo@1", cwd=str(self.tmp))
        self.assertEqual(code, 1)
        self.assertIn("not understood", err)


class SharedRecordTest(unittest.TestCase):
    """The records of a session, written aside and replaced, and read: on
    Windows another process may have the file open for a moment (#148)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-shared-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        for name, value in (("RETRY_SHARING", True), ("SHARING_PAUSE", 0)):
            patcher = mock.patch.object(base, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def refused_once(self, real):
        count = []

        def refused(*args, **kwargs):
            count.append(1)
            if len(count) == 1:
                raise PermissionError(13, "Permission denied")
            return real(*args, **kwargs)
        return refused, count

    def test_a_replace_refused_for_a_moment_is_done(self):
        path = self.tmp / "s" / "record.json"
        refused, count = self.refused_once(os.replace)
        with mock.patch.object(os, "replace", refused):
            launchers._write_json(path, {"a": 1})
        self.assertEqual(len(count), 2)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1})

    def test_a_read_refused_for_a_moment_is_done(self):
        path = self.tmp / "record.json"
        write(path, '{"a": 1}')
        refused, count = self.refused_once(open)
        with mock.patch("builtins.open", refused):
            self.assertEqual(launchers._read_json(path, "The record"), {"a": 1})
        self.assertEqual(len(count), 2)


if __name__ == "__main__":
    unittest.main()
