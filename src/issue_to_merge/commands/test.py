"""Run a command of a repo (its tests) with its local test environment and,
if the copy has one, its instance.

  itm test <repo>[@<n>] [--folder <dir>] [--full] [--instance N] [--wait [S]] -- <command> [<args> ...]

Example:
  itm test my-app@12 --folder server -- go test -count=1 ./...

The variables come from .itm/test-env/<repo>.env of the work folder (not
versioned), one KEY=value per line, as the repo's guide documents them. The
person writes it; itm reads it inside its process, passes it to the command
and never prints it, nor puts it on a command line. A long value that shows
in the output is replaced by <hidden>, and so is every line that looks like a
credential. Without the file it does not run: without its variables, tests
that need a database are skipped, and skipping is not passing.

With instances (the repo declared in catalog/instances.tsv, docs/instances.md),
a worktree runs against its own: the variables of
`<script> --instance N --env` go on top of the test environment. A worktree
without its instance is refused, and so is --instance with another number.
The clone runs with the default environment.

The command does not go through a shell: each argument arrives as it is (a
-run "A|B" of go test is not split). A bare name is looked up in PATH only; a
name with a path, relative to the folder where it runs. A .cmd or .bat goes
through cmd.exe, which interprets & | < > ^ % ! even quoted: an argument with
one of them is refused. It exits with the code of the command; after
--timeout seconds (an hour by default) the command is stopped, with whatever
it launched, and it exits with 124. If itm is interrupted, the command is
stopped too before the locks are released.

On screen goes little: if it passes, its last lines (where suites leave
their totals); if it fails, the lines that lead to the error and the end.
The whole output stays in .itm/outputs/, whose path is said at the end; with
--full it also goes whole to the screen, line by line.

Test runs of a repo go one at a time per instance (the suite lock): two
worktrees with different instances run at once. The whole suite of a folder
listed in catalog/serial-suites.tsv runs one at a time per repo, even across
instances (the suite-whole lock), with the reason of its row. If another run
holds a lock, it is refused and says which; with --wait [SECONDS] (half an
hour without a number) it waits for it, up to that limit.
"""
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import config, instances, locks, testenv
from ..base import ItmError, info
from ..repos import resolve_repo

FAILURE_LINE = re.compile(
    r"^\s*--- FAIL|^\s+\S+\.go:\d+:|^\s*(×|✗)|^\s*FAIL\b|^(FAIL|ERROR): |AssertionError|Error:|Traceback"
    r"|^\s*(Expected|Received)\b|\bfailed\b|\bpanic:"
)
FAILURE_LINES = 30
END_IF_FAILS = 10
END_IF_PASSES = 5
KEPT_OUTPUTS = 20
# What cmd.exe interprets in the arguments of a .cmd or .bat, even quoted.
CMD_METACHARACTERS = set('&|<>^%"!')


def configure(parser):
    parser.add_argument("repo", help="a repo of repos/, or <repo>@<n> for a worktree per issue")
    parser.add_argument("--folder", default=".", help="subfolder of the repo where the command runs")
    parser.add_argument("--full", action="store_true", help="also show the whole output while it runs")
    parser.add_argument("--instance", type=instances.number,
                        help="the instance (1 to 9; without it, the copy's own, or the default one in the clone)")
    parser.add_argument("--wait", nargs="?", type=locks.wait_seconds, const=locks.DEFAULT_WAIT, default=0,
                        metavar="SECONDS", help="with the suite held by another run, wait for it up to that limit "
                                                "(without a number, %d)" % locks.DEFAULT_WAIT)
    parser.add_argument("--timeout", type=int, default=3600, metavar="SECONDS",
                        help="stop the command after that many seconds (default 3600)")
    parser.add_argument("command", nargs="+", help="the command and its arguments, after --")


def new_output(root, name):
    place = Path(root) / config.STATE_DIR / "outputs"
    place.mkdir(parents=True, exist_ok=True)
    old = sorted(place.glob("test-*.log"), key=lambda p: p.stat().st_mtime)
    for old_path in old[:max(0, len(old) - KEPT_OUTPUTS + 1)]:
        try:
            old_path.unlink()
        except OSError:
            pass
    base = "test-%s-%s" % (name.replace("@", "-"), time.strftime("%Y%m%d-%H%M%S"))
    target, n = place / (base + ".log"), 2
    while True:
        try:
            return target, os.fdopen(os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY), "w",
                                     encoding="utf-8", newline="\n")
        except FileExistsError:
            target, n = place / ("%s-%d.log" % (base, n)), n + 1


def find_program(name, cwd):
    """The program to run: a name with a path is taken relative to the folder
    where it runs (cwd); a bare name is looked up only in PATH, never in the
    folder of itm (on Windows, shutil.which would look there first)."""
    if "/" in name or "\\" in name:
        path = Path(cwd) / name
        return str(path) if path.is_file() else name
    extensions = [""]
    if os.name == "nt":
        extensions = [e.lower() for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
        if os.path.splitext(name)[1].lower() in extensions:
            extensions = [""]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder or not os.path.isabs(folder):
            continue
        for extension in extensions:
            candidate = os.path.join(folder, name + extension)
            if os.path.isfile(candidate) and (os.name == "nt" or os.access(candidate, os.X_OK)):
                return candidate
    return name


def _check_cmd(program, arguments):
    """A .cmd or .bat runs through cmd.exe, which interprets &, |, <, >, ^, %
    and ! even in quoted arguments: such an argument would not arrive as it
    is, so it is refused."""
    if os.path.splitext(program)[1].lower() in (".cmd", ".bat"):
        bad = [a for a in arguments if CMD_METACHARACTERS & set(a)]
        if bad:
            raise ItmError("%s runs through cmd.exe, which would interpret %s: it is not run. Use the program it "
                           "calls (node, python...) directly." % (os.path.basename(program), bad[0]))


def _kill_tree(proc):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def run(cwd, command, variables, write, timeout=3600):
    """Run the command with the variables on top of the environment of itm,
    and give each line of its output, already hidden, to `write`. Returns its
    exit code, or None if it was stopped at the time limit. The command and
    whatever it launched are stopped too if itm is interrupted: the locks
    are not released with tests still writing to the instance."""
    program = find_program(command[0], cwd)
    _check_cmd(program, command[1:])
    env = dict(os.environ, **variables)
    apart = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    try:
        proc = subprocess.Popen([program] + list(command[1:]), cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **apart)
    except OSError as error:
        raise ItmError("%s could not run: %s." % (command[0], error.strerror or error))
    values, always = list(variables.values()), testenv.always_hidden(variables)
    stopped = []

    def stop():
        stopped.append(True)
        _kill_tree(proc)

    # A SIGTERM (an agent that stops itm) goes through the finally below, as
    # Ctrl+C does.
    previous = None
    if os.name != "nt" and threading.current_thread() is threading.main_thread():
        def interrupted(signum, frame):
            raise KeyboardInterrupt()
        previous = signal.signal(signal.SIGTERM, interrupted)
    timer = threading.Timer(timeout, stop)
    timer.daemon = True
    timer.start()
    finished = False
    try:
        for raw in proc.stdout:
            write(instances.redact(raw.decode("utf-8", "replace").rstrip("\r\n"), values, always))
        code = proc.wait()
        finished = True
    finally:
        timer.cancel()
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        if not finished:
            _kill_tree(proc)
            proc.wait()
    return None if stopped else code


def execute(args):
    root = config.require_root()
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise ItmError("Missing the command, after --.")
    copy = resolve_repo(root, args.repo)
    name = args.repo
    repo = testenv.repo_of(name)
    folder = testenv.relative_folder(copy, args.folder)
    cwd = copy / folder
    if not cwd.is_dir():
        raise ItmError("%s is not a folder inside %s." % (args.folder, name))
    if not 1 <= args.timeout <= 86400:
        raise ItmError("--timeout goes from 1 to 86400 seconds.")
    variables = testenv.read(root, repo)
    if variables is None:
        raise ItmError("%s is missing: without the test environment of %s, its tests that need a database or a "
                       "service are skipped, and skipping is not passing. The person writes it, one KEY=value per "
                       "line, as the repo's guide documents them." % (testenv.path(root, repo), repo))
    info("with the test environment of %s: %d variable(s)" % (repo, len(variables)))
    variables, n = testenv.with_instance(root, copy, name, variables, args.instance)
    if n:
        info("against instance %d of %s" % (n, name))
    sys.stdout.flush()
    reason = testenv.serial_reason(root, repo, folder, command)
    with testenv.whole_suite_lock(root, repo, [reason], "itm test", args.wait), \
            testenv.suite_lock(root, repo, n, "itm test", args.wait):
        return _run_and_summarize(root, args, cwd, name, command, variables)


def _run_and_summarize(root, args, cwd, name, command, variables):
    path, handle = new_output(root, name)
    lines = []

    def write(line):
        handle.write(line + "\n")
        lines.append(line)
        if args.full:
            print(line, flush=True)

    try:
        code = run(cwd, command, variables, write, args.timeout)
    finally:
        handle.close()
    if code is None:
        info("Stopped: it took more than %d s (--timeout)." % args.timeout)
        code = 124
    if not args.full:
        summary(code, lines)
    info("Whole output: %s" % path)
    return code


def summary(code, lines):
    if code == 0:
        info("Passed (exit 0), %d lines of output. The end:" % len(lines))
        for line in lines[-END_IF_PASSES:]:
            info("  " + line)
        return
    info("Failed (exit %d), %d lines of output." % (code, len(lines)))
    failing = [i for i, line in enumerate(lines) if FAILURE_LINE.search(line)][:FAILURE_LINES]
    if failing:
        info("What leads to the error:")
        for i in failing:
            info("  " + lines[i])
    end = [line for i, line in enumerate(lines[-END_IF_FAILS:], len(lines) - min(len(lines), END_IF_FAILS))
           if i not in failing]
    if end:
        info("The end:")
        for line in end:
            info("  " + line)
