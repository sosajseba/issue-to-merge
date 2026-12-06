"""What runs the passes of the autopilot: `itm autopilot loop` and the
definitions `itm autopilot install` writes (a systemd user timer, a
LaunchAgent, a task of the Task Scheduler).

A session started by a pass outlives it: a fake pass (a script that launches
a fake agent headless, as a pass does, and exits) is run as each scheduler
runs it, and what the scheduler does when the pass ends is done to it (the
process group cut, as launchd does without AbandonProcessGroup; on Windows,
the job of the task closed with its processes). On a CI runner the
definitions are also handed to the real scheduler of each system, which runs
the fake pass: systemd (when the user manager answers), launchd and the Task
Scheduler. No real agent is ever launched."""
import contextlib
import io
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from issue_to_merge import launchers, processes
from issue_to_merge.autopilot import schedulers
from issue_to_merge.base import ItmError

from .helpers import SRC, run_itm, write

ON_CI = os.environ.get("GITHUB_ACTIONS") == "true"

FAKE_AGENT = r'''
import json, os, sys, time
out = os.environ["FAKE_AGENT_OUT"]
with open(os.path.join(out, "agent.tmp"), "w") as handle:
    json.dump({"pid": os.getpid()}, handle)
os.replace(os.path.join(out, "agent.tmp"), os.path.join(out, "agent.json"))
for _ in range(1200):
    time.sleep(0.1)
'''

# The fake pass: launches the fake agent headless, as a pass does, writes
# down the session (or why it was refused) and exits. On Windows it can
# first put itself in a job, as the Task Scheduler does with a task: "kill"
# ends the processes of the job when it closes, "breakaway" also lets them
# out.
FAKE_PASS = r'''
import json, os, sys
src, root, agent, out, job = sys.argv[1:6]
sys.path.insert(0, src)
if job != "none":
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000 | (0x800 if job == "breakaway" else 0)
    assert kernel.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)), ctypes.get_last_error()
    assert kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()), ctypes.get_last_error()
from issue_to_merge import launchers
from issue_to_merge.base import ItmError
try:
    session = launchers.launch(root, "demo@7", [sys.executable, agent], env={"FAKE_AGENT_OUT": out},
                               launcher="headless")
except ItmError as error:
    result = {"refused": str(error)}
else:
    result = {"session": session}
with open(os.path.join(out, "pass.tmp"), "w") as handle:
    json.dump(dict(result, pass_pid=os.getpid()), handle)
os.replace(os.path.join(out, "pass.tmp"), os.path.join(out, "pass.json"))
'''


def wait_for(check, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.2)
    return check()


class EveryTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(schedulers.parse_every("10m"), 600)
        self.assertEqual(schedulers.parse_every("15"), 900)
        self.assertEqual(schedulers.parse_every("90s"), 90)
        self.assertEqual(schedulers.parse_every("1H"), 3600)

    def test_refused(self):
        for text in ("", "m", "10x", "-5m", "30s", "2d", "25h", "1.5m", "\u00b2m", "\u0661\u0660"):
            with self.assertRaises(ItmError, msg=text):
                schedulers.parse_every(text)

    def test_durations_of_the_task(self):
        self.assertEqual(schedulers._duration(600), "PT10M")
        self.assertEqual(schedulers._duration(5400), "PT1H30M")
        self.assertEqual(schedulers._duration(90), "PT1M30S")


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-sched-"))
        self.root = self.tmp / "work folder"
        write(self.root / "itm.env", "")
        self.home = self.tmp / "home"
        self.out = self.tmp / "out"
        self.out.mkdir()
        self.agent = self.tmp / "agent.py"
        write(self.agent, FAKE_AGENT)
        self.fake_pass = self.tmp / "pass.py"
        write(self.fake_pass, FAKE_PASS)
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.addCleanup(self.cut_session)

    def cut_session(self):
        session = launchers.load(self.root, "demo@7")
        if launchers.alive(session):
            processes.kill_tree(session["pid"])
            wait_for(lambda: not launchers.alive(session), 10)

    def pass_argv(self, job="none"):
        return [sys.executable, str(self.fake_pass), SRC, str(self.root), str(self.agent), str(self.out), job]

    def launched(self, seconds=90):
        path = self.out / "pass.json"
        self.assertTrue(wait_for(path.is_file, seconds), "the fake pass did not run")
        return json.loads(path.read_text(encoding="utf-8"))

    def outlives(self, result):
        """The session the fake pass started is alive, and so is its agent,
        after the pass ended."""
        self.assertIn("session", result, result.get("refused"))
        self.assertTrue(wait_for(lambda: processes.fingerprint(result["pass_pid"]) is None, 30),
                        "the fake pass did not end")
        agent = self.out / "agent.json"
        self.assertTrue(wait_for(agent.is_file, 30), "the fake agent did not start")
        # A moment, for whatever ends the processes of the pass.
        time.sleep(2)
        self.assertTrue(launchers.alive(launchers.load(self.root, "demo@7")), "the session ended with the pass")
        pid = json.loads(agent.read_text(encoding="utf-8"))["pid"]
        self.assertIsNotNone(processes.fingerprint(pid), "the agent ended with the pass")


ODD = ["plain", 'with "double" quotes', "with  spaces", "50% and $HOME and ${X}", "back\\slash\\", "ñandú", ""]


class DefinitionsTest(Folder):
    def test_systemd(self):
        files, commands = schedulers.install(self.root, 600, system="linux", home=self.home, argv=["/bin/py"] + ODD,
                                             path="/usr/bin:/bin")
        name = schedulers.name_of(self.root)
        self.assertEqual([p.name for p in files], [name + ".service", name + ".timer"])
        self.assertEqual(files[0].parent, self.home.resolve() / ".config" / "systemd" / "user")
        service = files[0].read_text(encoding="utf-8")
        timer = files[1].read_text(encoding="utf-8")
        self.assertIn("\nType=oneshot\n", service)
        self.assertIn("\nKillMode=process\n", service)
        self.assertIn('\nEnvironment="PATH=/usr/bin:/bin"\n', service)
        self.assertIn("\nWorkingDirectory=%s\n" % self.root.resolve(), service)
        self.assertIn('ExecStart="/bin/py" "plain" "with \\"double\\" quotes" "with  spaces" '
                      '"50%% and $$HOME and $${X}" "back\\\\slash\\\\" "ñandú" ""\n', service)
        self.assertIn("\nOnUnitInactiveSec=600s\n", timer)
        self.assertIn("\nWantedBy=timers.target\n", timer)
        self.assertEqual(commands[-1], ["systemctl", "--user", "enable", "--now", name + ".timer"])

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze checks the units where systemd is")
    def test_systemd_accepts_the_units(self):
        files, _ = schedulers.install(self.root, 600, system="linux", home=self.home)
        result = subprocess.run(["systemd-analyze", "--user", "verify"] + [str(p) for p in files],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", "replace"))

    def test_launchd(self):
        files, commands = schedulers.install(self.root, 900, system="macos", home=self.home,
                                             argv=["/bin/py"] + ODD, path="/usr/bin:/bin")
        self.assertEqual(files[0].parent, self.home.resolve() / "Library" / "LaunchAgents")
        with open(str(files[0]), "rb") as handle:
            plist = plistlib.load(handle)
        self.assertEqual(plist["ProgramArguments"], ["/bin/py"] + ODD)
        self.assertIs(plist["AbandonProcessGroup"], True)
        self.assertEqual(plist["StartInterval"], 900)
        self.assertEqual(plist["WorkingDirectory"], str(self.root.resolve()))
        self.assertEqual(plist["EnvironmentVariables"], {"PATH": "/usr/bin:/bin"})
        self.assertEqual(plist["Label"], schedulers.launchd_label(self.root))
        self.assertEqual(commands[-1][:2], ["launchctl", "bootstrap"])
        self.assertEqual(commands[-1][-1], str(files[0]))

    @unittest.skipUnless(sys.platform == "darwin", "plutil is of macOS")
    def test_plutil_accepts_the_plist(self):
        files, _ = schedulers.install(self.root, 600, system="macos", home=self.home)
        result = subprocess.run(["plutil", "-lint", str(files[0])], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", "replace"))

    def test_task(self):
        argv = ["C:\\Python\\python.exe"] + [a for a in ODD if a]
        files, commands = schedulers.install(self.root, 600, system="windows", home=self.home, argv=argv,
                                             user="DOMAIN\\someone")
        self.assertEqual(files[0].parent, self.root.resolve() / ".itm" / "autopilot" / "scheduler")
        data = files[0].read_bytes()
        self.assertTrue(data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"), "UTF-16 with its BOM")
        tree = ET.fromstring(data.decode("utf-16").replace('encoding="UTF-16"', ""))
        ns = {"t": schedulers.TASK_NAMESPACE}
        self.assertEqual(tree.find("t:Triggers/t:TimeTrigger/t:Repetition/t:Interval", ns).text, "PT10M")
        self.assertEqual(tree.find("t:Settings/t:MultipleInstancesPolicy", ns).text, "IgnoreNew")
        self.assertEqual(tree.find("t:Principals/t:Principal/t:UserId", ns).text, "DOMAIN\\someone")
        self.assertEqual(tree.find("t:Principals/t:Principal/t:LogonType", ns).text, "InteractiveToken")
        self.assertEqual(tree.find("t:Actions/t:Exec/t:Command", ns).text, argv[0])
        self.assertEqual(tree.find("t:Actions/t:Exec/t:WorkingDirectory", ns).text, str(self.root.resolve()))
        arguments = tree.find("t:Actions/t:Exec/t:Arguments", ns).text
        self.assertEqual(arguments, subprocess.list2cmdline(argv[1:]))
        if os.name == "nt":
            self.assertEqual(_split_windows(arguments), argv[1:])
        self.assertEqual(commands, [["schtasks", "/Create", "/TN", schedulers.name_of(self.root), "/XML",
                                     str(files[0]), "/F"]])

    def test_a_line_break_does_not_go_in(self):
        for system in schedulers.SYSTEMS:
            with self.assertRaises(ItmError, msg=system):
                schedulers.install(self.root, 600, system=system, home=self.home, argv=["/bin/py", "a\nb"])

    def test_one_name_per_work_folder(self):
        other = self.tmp / "other"
        other.mkdir()
        self.assertEqual(schedulers.name_of(self.root), schedulers.name_of(self.root / "." / ""))
        self.assertNotEqual(schedulers.name_of(self.root), schedulers.name_of(other))

    def test_the_pass_is_this_package(self):
        argv = schedulers.pass_argv()
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[-2:], ["autopilot", "pass"])
        self.assertEqual(os.path.realpath(argv[-3]), os.path.realpath(SRC))


def _split_windows(text):
    import ctypes
    from ctypes import wintypes
    shell = ctypes.WinDLL("shell32")
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    count = ctypes.c_int()
    words = shell.CommandLineToArgvW("program " + text, ctypes.byref(count))
    try:
        return [words[i] for i in range(1, count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(words)


class CommandTest(Folder):
    def test_install_writes_and_says_how_to_turn_it_on(self):
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config")}
        code, out, err = run_itm("autopilot", "install", "--every", "15m", cwd=str(self.root), extra_env=env)
        self.assertEqual(code, 0, err)
        self.assertIn("Nothing runs yet", err + out)
        self.assertIn("--enable", err + out)
        self.assertIn("To turn it off later: ", err + out)
        self.assertIn(schedulers.name_of(self.root), err + out)
        written = [line.split("written: ", 1)[1] for line in (err + out).splitlines() if "written: " in line]
        self.assertTrue(written and all(os.path.isfile(p) for p in written), err + out)

    def test_install_refuses_a_bad_every(self):
        code, out, err = run_itm("autopilot", "install", "--every", "10x", cwd=str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("--every", err)

    def test_install_enable_runs_the_commands(self):
        ran = []
        with mock.patch.object(schedulers, "_run", side_effect=lambda argv: ran.append(argv)):
            _, commands = schedulers.install(self.root, 600, system="linux", home=self.home)
            schedulers.enable(commands, "linux")
        self.assertEqual(ran, commands)

    def test_launchd_boots_out_first_and_goes_on_if_nothing_was_loaded(self):
        ran = []

        def run(argv):
            ran.append(argv[1])
            if argv[1] == "bootout":
                raise ItmError("not loaded")
        with mock.patch.object(schedulers, "_run", side_effect=run):
            _, commands = schedulers.install(self.root, 600, system="macos", home=self.home)
            schedulers.enable(commands, "macos")
        self.assertEqual(ran, ["bootout", "bootstrap"])

    def test_a_failed_enable_is_an_error(self):
        with mock.patch.object(schedulers, "_run", side_effect=ItmError("systemctl failed")):
            _, commands = schedulers.install(self.root, 600, system="linux", home=self.home)
            with self.assertRaises(ItmError):
                schedulers.enable(commands, "linux")


class LoopTest(Folder):
    def test_passes_each_in_a_process_until_the_count(self):
        slept, ran = [], []

        def run(argv, cwd):
            ran.append((argv, cwd))
            return 1 if len(ran) == 2 else 0
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            done = schedulers.loop(self.root, 600, argv=["itm", "pass"], passes=3, sleep=slept.append, run=run)
        self.assertEqual(done, 3)
        self.assertEqual(ran, [(["itm", "pass"], str(self.root))] * 3)
        self.assertEqual(len(slept), 2, "no wait after the last one")
        self.assertTrue(all(590 <= s <= 600 for s in slept), slept)

    def test_a_pass_that_cannot_start_is_an_error(self):
        def run(argv, cwd):
            raise FileNotFoundError(2, "No such file")
        with self.assertRaises(ItmError):
            schedulers.loop(self.root, 600, argv=["missing"], sleep=lambda s: None, run=run)

    def test_ctrl_c_stops_the_loop(self):
        def run(argv, cwd):
            raise KeyboardInterrupt()
        with contextlib.redirect_stderr(io.StringIO()) as said, contextlib.redirect_stdout(said):
            self.assertEqual(schedulers.loop(self.root, 600, argv=["itm"], sleep=lambda s: None, run=run), 0)
        self.assertIn("sessions that run go on", said.getvalue())

    def test_a_real_pass_runs_in_its_own_process(self):
        # The pass of the package itself, in a work folder without repos.
        done = schedulers.loop(self.root, 60, passes=1, sleep=lambda s: None,
                               run=lambda argv, cwd: subprocess.call(argv, cwd=cwd, stdout=subprocess.DEVNULL,
                                                                     stderr=subprocess.DEVNULL))
        self.assertEqual(done, 1)

    def test_the_session_outlives_the_loop(self):
        schedulers.loop(self.root, 60, argv=self.pass_argv(), passes=1, sleep=lambda s: None)
        self.outlives(self.launched())


class OutlivesTest(Folder):
    """What a scheduler does to a pass that ended, done by hand."""

    @unittest.skipIf(os.name == "nt", "a process group is of Linux and macOS")
    def test_the_session_is_not_in_the_group_of_the_pass(self):
        # launchd without AbandonProcessGroup cuts the group of the pass: the
        # session is in a session and a group of its own.
        process = subprocess.Popen(self.pass_argv(), start_new_session=True)
        process.wait(60)
        result = self.launched(5)
        self.outlives(result)
        agent = json.loads((self.out / "agent.json").read_text(encoding="utf-8"))["pid"]
        self.assertNotEqual(os.getpgid(agent), process.pid)
        self.assertNotEqual(os.getsid(agent), process.pid)

    @unittest.skipUnless(os.name == "nt", "a job object is of Windows")
    def test_the_job_of_the_task_closes(self):
        subprocess.run(self.pass_argv("breakaway"), timeout=60)
        self.outlives(self.launched(5))

    @unittest.skipUnless(os.name == "nt", "a job object is of Windows")
    def test_a_job_that_keeps_its_processes_refuses_the_launch(self):
        subprocess.run(self.pass_argv("kill"), timeout=60)
        result = self.launched(5)
        self.assertIn("refused", result)
        self.assertIn("job", result["refused"])
        self.assertIsNone(launchers.load(self.root, "demo@7"))


def _user_systemd():
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        return False
    try:
        answer = subprocess.run(["systemctl", "--user", "is-system-running"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return answer.stdout.strip() in (b"running", b"degraded", b"starting")


@unittest.skipUnless(ON_CI, "the real schedulers are only touched on a CI runner")
class RealSchedulerTest(Folder):
    """The definitions of install, with the fake pass in place of the pass,
    run by the real scheduler of the system."""

    def setUp(self):
        super().setUp()
        self.name = "itm-test-%s" % uuid.uuid4().hex[:8]

    @unittest.skipUnless(sys.platform.startswith("linux"), "systemd is of Linux")
    def test_systemd(self):
        if not _user_systemd():
            # Only a container (the job of Python 3.8) has no systemd; on the
            # runner itself the test runs, or fails.
            if os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
                self.skipTest("the systemd user manager does not run in a container")
            self.fail("the systemd user manager does not answer on this runner")
        service, _ = schedulers.systemd_units(self.root, self.pass_argv(), 600, os.environ.get("PATH", ""))
        unit = self.tmp / (self.name + ".service")
        write(unit, service)
        subprocess.run(["systemctl", "--user", "link", str(unit)], check=True)
        self.addCleanup(subprocess.run, ["systemctl", "--user", "disable", self.name + ".service"])
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        # A oneshot: start returns when the pass ended, and systemd has
        # stopped what it stops.
        subprocess.run(["systemctl", "--user", "start", self.name + ".service"], check=True, timeout=120)
        self.outlives(self.launched(5))

    @unittest.skipUnless(sys.platform == "darwin", "launchd is of macOS")
    def test_launchd(self):
        plist = self.tmp / (self.name + ".plist")
        data = plistlib.loads(schedulers.launchd_plist(self.root, self.pass_argv(), 600, os.environ.get("PATH", ""),
                                                       self.tmp / "launchd.log"))
        data["Label"] = "io.github.issue-to-merge." + self.name
        plist.write_bytes(plistlib.dumps(data))
        domain = "gui/%d" % os.getuid()
        subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)
        self.addCleanup(subprocess.run, ["launchctl", "bootout", "%s/%s" % (domain, data["Label"])])
        # RunAtLoad: the pass runs at once.
        self.outlives(self.launched())

    @unittest.skipUnless(os.name == "nt", "the Task Scheduler is of Windows")
    def test_task_scheduler(self):
        user = os.environ.get("USERNAME")
        if os.environ.get("USERDOMAIN"):
            user = "%s\\%s" % (os.environ["USERDOMAIN"], user)
        xml = self.tmp / (self.name + ".xml")
        xml.write_bytes(schedulers.windows_task(self.root, self.pass_argv(), 600, user).encode("utf-16"))
        subprocess.run(["schtasks", "/Create", "/TN", self.name, "/XML", str(xml), "/F"], check=True)
        self.addCleanup(subprocess.run, ["schtasks", "/Delete", "/TN", self.name, "/F"])
        subprocess.run(["schtasks", "/Run", "/TN", self.name], check=True)
        self.outlives(self.launched())


if __name__ == "__main__":
    unittest.main()
