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

from issue_to_merge import launchers, processes
from issue_to_merge.base import ItmError
from tests.helpers import run_itm, write

# The fake agent: writes its arguments, its marker and its pid, says hello
# on its output, and waits. A Ctrl+C (SIGINT, or SIGBREAK on Windows) is
# written down before it ends; with --stubborn it ignores it, and only the
# cut of the tree ends it.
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
for _ in range(600):
    time.sleep(0.1)
'''

ODD = ["plain", 'with "double" quotes', "with 'single' quotes", "with  spaces", "line\nbreak",
       "", "back\\slash\\", 'ends with \\"', "tab\there", "ñandü"]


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

    def test_logs_point_to_tmux(self):
        session = self.launch("demo@3", [], "tmux")
        code, out, err = run_itm("autopilot", "logs", "demo@3", cwd=str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("tmux attach -t itm-autopilot", err)
        launchers.close(session, grace=20)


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


if __name__ == "__main__":
    unittest.main()
