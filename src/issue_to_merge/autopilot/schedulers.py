"""What runs `itm autopilot pass` every few minutes: a loop in the foreground,
on every system, or the scheduler of the system.

  itm autopilot loop [--every 10m]
        a pass now and then one every 10 minutes, until Ctrl+C. Each pass is a
        process of its own; the sessions it launches are not its children for
        long and outlive it, and the loop: a Ctrl+C stops the passes, not the
        sessions (`itm autopilot stop` cuts them).
  itm autopilot install [--every 10m] [--enable]
        writes the definition of the system's scheduler for this work folder
        and says how to turn it on; --enable turns it on, which is the
        person's call:
          Linux    a systemd user timer and its service, in
                   ~/.config/systemd/user/, with KillMode=process: when the
                   pass ends, systemd stops only the pass, not the sessions.
                   A user timer runs while the user is logged in; to run it
                   without a login, `loginctl enable-linger` (the person's
                   call).
          macOS    a LaunchAgent in ~/Library/LaunchAgents/, with
                   AbandonProcessGroup: launchd does not end what the pass
                   started.
          Windows  a task of the Task Scheduler (its definition, in
                   .itm/autopilot/scheduler/), run while the user is logged
                   on. A task runs in a job object; the sessions are started
                   out of it, so the end of the task does not end them.

The scheduler starts this same Python with this same package, in the work
folder. On Linux and macOS it keeps the PATH of whoever installs it (the
agent, git and tmux are found the same way); on Windows the task runs with
the environment of the user. Run install again after moving the package or the work
folder, or to change --every; one work folder has one definition, named
after its path (itm-autopilot-<id>). Two passes never overlap: a pass waits
for none, it takes the lock of the autopilot or ends.

To turn it off (`itm autopilot pause` only stops the launches):
  Linux    systemctl --user disable --now itm-autopilot-<id>.timer
  macOS    launchctl bootout gui/$(id -u)/io.github.issue-to-merge.itm-autopilot-<id>
  Windows  schtasks /Delete /TN itm-autopilot-<id> /F
`itm autopilot install` prints the name of this work folder's.
"""
import hashlib
import os
import plistlib
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape

from .. import config, launchers
from ..base import ItmError, info, warn

DEFAULT_EVERY = "10m"
MIN_SECONDS = 60
MAX_SECONDS = 24 * 3600
SYSTEMS = ("linux", "macos", "windows")
TASK_NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def parse_every(text):
    """Seconds of `10m`, `90s`, `1h` or `15` (minutes)."""
    text = (text or "").strip().lower()
    units = {"s": 1, "m": 60, "h": 3600}
    number, unit = (text[:-1], text[-1]) if text[-1:] in units else (text, "m")
    if not re.match(r"^[0-9]+$", number):
        raise ItmError("--every is a number of minutes, or one with s, m or h (90s, 10m, 1h): %r is not." % text)
    seconds = int(number) * units[unit]
    if not MIN_SECONDS <= seconds <= MAX_SECONDS:
        raise ItmError("--every goes from one minute to a day: %s is not." % text)
    return seconds


def this_system():
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    raise ItmError("There is no scheduler of itm for %s: run `itm autopilot loop`." % sys.platform)


def name_of(root):
    """itm-autopilot-<id>: one definition per work folder."""
    digest = hashlib.sha256(str(Path(root).resolve()).encode("utf-8")).hexdigest()[:10]
    return "itm-autopilot-%s" % digest


def pass_argv():
    return launchers.itm_argv("autopilot", "pass")


def _no_line_breaks(values):
    for value in values:
        if "\n" in value or "\r" in value or "\0" in value:
            raise ItmError("%r has a line break: it does not go in a scheduler's definition." % value)


# --- Linux: systemd

def _systemd_word(value, variables=True):
    """One word of a systemd line, between double quotes: \\ and " escaped,
    and % doubled, so that no specifier changes it; in ExecStart, $ too, so
    that no variable does (Environment= expands none)."""
    value = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if variables:
        value = value.replace("$", "$$")
    return '"%s"' % value


def systemd_units(root, argv, seconds, path):
    """(service, timer) of the systemd user units."""
    root = str(root)
    _no_line_breaks([root, path] + list(argv))
    service = "\n".join([
        "# Written by `itm autopilot install`; run it again to change it.",
        "[Unit]",
        "Description=itm autopilot pass (%s)" % root.replace("%", "%%"),
        "",
        "[Service]",
        "Type=oneshot",
        "WorkingDirectory=%s" % root.replace("%", "%%"),
        "Environment=%s" % _systemd_word("PATH=" + path, variables=False),
        "ExecStart=%s" % " ".join(_systemd_word(a) for a in argv),
        "# The sessions the pass starts outlive it: when it ends, only the pass is stopped.",
        "KillMode=process",
        "TimeoutStartSec=1h",
        "",
    ])
    timer = "\n".join([
        "# Written by `itm autopilot install`; run it again to change it.",
        "[Unit]",
        "Description=itm autopilot, a pass every %ds (%s)" % (seconds, root.replace("%", "%%")),
        "",
        "[Timer]",
        "OnActiveSec=1min",
        "OnBootSec=2min",
        "OnUnitInactiveSec=%ds" % seconds,
        "AccuracySec=30s",
        "",
        "[Install]",
        "WantedBy=timers.target",
        "",
    ])
    return service, timer


# --- macOS: launchd

def launchd_label(root):
    return "io.github.issue-to-merge.%s" % name_of(root)


def launchd_plist(root, argv, seconds, path, log):
    """The LaunchAgent, as bytes."""
    _no_line_breaks([str(root), path, str(log)] + list(argv))
    return plistlib.dumps({
        "Label": launchd_label(root),
        "ProgramArguments": list(argv),
        "WorkingDirectory": str(root),
        "EnvironmentVariables": {"PATH": path},
        "StartInterval": seconds,
        "RunAtLoad": True,
        # launchd ends the process group of a job when it exits, unless this:
        # the sessions the pass starts outlive it.
        "AbandonProcessGroup": True,
        "ProcessType": "Background",
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
    })


# --- Windows: the Task Scheduler

def _duration(seconds):
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return "PT" + "".join("%d%s" % (v, u) for v, u in ((hours, "H"), (minutes, "M"), (secs, "S")) if v)


def windows_task(root, argv, seconds, user=None, start=None):
    """The definition of the task, as the text of its XML."""
    _no_line_breaks([str(root)] + list(argv))
    start = start or time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 60))
    principal = ["    <Principal id=\"Author\">"]
    if user:
        principal.append("      <UserId>%s</UserId>" % escape(user))
    principal += ["      <LogonType>InteractiveToken</LogonType>", "      <RunLevel>LeastPrivilege</RunLevel>",
                  "    </Principal>"]
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-16"?>',
        '<Task version="1.2" xmlns="%s">' % TASK_NAMESPACE,
        "  <RegistrationInfo>",
        "    <Description>%s</Description>" % escape(
            "itm autopilot pass (%s). Written by `itm autopilot install`; run it again to change it." % root),
        "  </RegistrationInfo>",
        "  <Triggers>",
        "    <TimeTrigger>",
        "      <StartBoundary>%s</StartBoundary>" % start,
        "      <Enabled>true</Enabled>",
        "      <Repetition>",
        "        <Interval>%s</Interval>" % _duration(seconds),
        "        <StopAtDurationEnd>false</StopAtDurationEnd>",
        "      </Repetition>",
        "    </TimeTrigger>",
        "  </Triggers>",
        "  <Principals>",
    ] + principal + [
        "  </Principals>",
        "  <Settings>",
        # Two passes never overlap anyway (the lock); a new one is not started.
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
        "    <StartWhenAvailable>true</StartWhenAvailable>",
        "    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>",
        "    <Enabled>true</Enabled>",
        "  </Settings>",
        '  <Actions Context="Author">',
        "    <Exec>",
        "      <Command>%s</Command>" % escape(argv[0]),
        "      <Arguments>%s</Arguments>" % escape(subprocess.list2cmdline(argv[1:])),
        "      <WorkingDirectory>%s</WorkingDirectory>" % escape(str(root)),
        "    </Exec>",
        "  </Actions>",
        "</Task>",
        "",
    ])


# --- install

def _run(argv):
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        raise ItmError("%s could not run: %s." % (argv[0], error))
    if result.returncode != 0:
        said = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
        raise ItmError("%s failed (%d)%s" % (" ".join(argv[:3]), result.returncode, ": " + said if said else "."))
    return result


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(str(temporary), "wb") as handle:
        handle.write(data)
    os.replace(str(temporary), str(path))


def install(root, seconds, system=None, home=None, argv=None, path=None, user=None):
    """Write the scheduler's definition for `root`. Returns (files written,
    the commands that turn it on, each one an argument list)."""
    root = Path(root).resolve()
    system = system or this_system()
    if home:
        home = Path(home).resolve()
        config_home = home / ".config"
    else:
        home = Path.home()
        config_home = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    argv = list(argv or pass_argv())
    path = os.environ.get("PATH", "") if path is None else path
    name = name_of(root)
    if system == "linux":
        folder = config_home / "systemd" / "user"
        service, timer = systemd_units(root, argv, seconds, path)
        files = [folder / (name + ".service"), folder / (name + ".timer")]
        _write(files[0], service.encode("utf-8"))
        _write(files[1], timer.encode("utf-8"))
        return files, [["systemctl", "--user", "daemon-reload"],
                       ["systemctl", "--user", "enable", "--now", name + ".timer"]]
    if system == "macos":
        plist = home / "Library" / "LaunchAgents" / (launchd_label(root) + ".plist")
        log = root / config.STATE_DIR / "autopilot" / "scheduler.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        _write(plist, launchd_plist(root, argv, seconds, path, log))
        domain = "gui/%d" % os.getuid() if hasattr(os, "getuid") else "gui/<uid>"
        # bootout first: a LaunchAgent already loaded keeps its old definition.
        return [plist], [["launchctl", "bootout", "%s/%s" % (domain, launchd_label(root))],
                         ["launchctl", "bootstrap", domain, str(plist)]]
    if system == "windows":
        if user is None and os.environ.get("USERNAME"):
            user = "%s\\%s" % (os.environ["USERDOMAIN"], os.environ["USERNAME"]) \
                if os.environ.get("USERDOMAIN") else os.environ["USERNAME"]
        xml = root / config.STATE_DIR / "autopilot" / "scheduler" / (name + ".xml")
        # schtasks reads the definition in UTF-16, as its first line says.
        _write(xml, windows_task(root, argv, seconds, user).encode("utf-16"))
        return [xml], [["schtasks", "/Create", "/TN", name, "/XML", str(xml), "/F"]]
    raise ItmError("Unknown system: %s (%s)." % (system, ", ".join(SYSTEMS)))


def enable(commands, system):
    for index, command in enumerate(commands):
        try:
            _run(command)
        except ItmError:
            # A LaunchAgent that was not loaded has nothing to boot out.
            if system == "macos" and index == 0:
                continue
            raise


def configure_install(parser):
    parser.add_argument("--every", default=DEFAULT_EVERY, help="how often a pass runs: 10m (the default), 90s, 1h")
    parser.add_argument("--enable", action="store_true",
                        help="turn it on, besides writing it (the person's call)")


def execute_install(args):
    root = config.require_root()
    seconds = parse_every(args.every)
    system = this_system()
    files, commands = install(root, seconds, system=system)
    for path in files:
        info("written: %s" % path)
    if args.enable:
        enable(commands, system)
        info("The autopilot runs a pass every %s. `itm autopilot pause` stops the launches; to turn the scheduler "
             "off: %s" % (args.every, off_command(root, system)))
        if system == "linux":
            info("A user timer runs while you are logged in; `loginctl enable-linger` keeps it running without a "
                 "login (your call).")
        return 0
    info("Nothing runs yet. To turn it on: itm autopilot install --every %s --enable, or:" % args.every)
    for index, command in enumerate(commands):
        info("  " + (subprocess.list2cmdline(command) if system == "windows" else shlex.join(command))
             + ("   (only if it was already loaded)" if system == "macos" and index == 0 else ""))
    info("To turn it off later: %s" % off_command(root, system))
    return 0


def off_command(root, system):
    name = name_of(root)
    if system == "linux":
        return "systemctl --user disable --now %s.timer" % name
    if system == "macos":
        return "launchctl bootout gui/%d/%s" % (os.getuid(), launchd_label(root))
    return "schtasks /Delete /TN %s /F" % name


# --- loop

def loop(root, seconds, argv=None, passes=None, sleep=time.sleep, run=subprocess.call):
    """A pass now and then one every `seconds`, each in a process of its own,
    until Ctrl+C (or `passes` of them). Returns how many ran."""
    argv = list(argv or pass_argv())
    done = 0
    try:
        while passes is None or done < passes:
            started = time.monotonic()
            try:
                code = run(argv, cwd=str(root))
            except OSError as error:
                raise ItmError("The pass could not be started: %s." % (error.strerror or error))
            done += 1
            if code != 0:
                warn("the pass ended with %d (itm doctor says why); the next one runs in %ds" % (code, seconds))
            if passes is not None and done >= passes:
                break
            sleep(max(0.0, seconds - (time.monotonic() - started)))
    except KeyboardInterrupt:
        info("The loop stopped; the sessions that run go on (`itm autopilot stop` cuts them).")
    return done


def configure_loop(parser):
    parser.add_argument("--every", default=DEFAULT_EVERY, help="how often a pass runs: 10m (the default), 90s, 1h")


def execute_loop(args):
    root = config.require_root()
    seconds = parse_every(args.every)
    info("A pass every %s, until Ctrl+C." % args.every)
    loop(root, seconds)
    return 0
