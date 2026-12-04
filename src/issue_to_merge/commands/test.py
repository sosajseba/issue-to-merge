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
-run "A|B" of go test is not split). It exits with the code of the command.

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
import subprocess
import sys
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


def configure(parser):
    parser.add_argument("repo", help="a repo of repos/, or <repo>@<n> for a worktree per issue")
    parser.add_argument("--folder", default=".", help="subfolder of the repo where the command runs")
    parser.add_argument("--full", action="store_true", help="also show the whole output while it runs")
    parser.add_argument("--instance", type=instances.number,
                        help="the instance (1 to 9; without it, the copy's own, or the default one in the clone)")
    parser.add_argument("--wait", nargs="?", type=locks.wait_seconds, const=locks.DEFAULT_WAIT, default=0,
                        metavar="SECONDS", help="with the suite held by another run, wait for it up to that limit "
                                                "(without a number, %d)" % locks.DEFAULT_WAIT)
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


def run(cwd, command, variables, write):
    """Run the command with the variables on top of the environment of itm,
    and give each line of its output, already hidden, to `write`. Returns its
    exit code."""
    executable = shutil.which(command[0]) or command[0]
    env = dict(os.environ, **variables)
    try:
        proc = subprocess.Popen([executable] + list(command[1:]), cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError as error:
        raise ItmError("%s could not run: %s." % (command[0], error.strerror or error))
    values = list(variables.values())
    for raw in proc.stdout:
        write(instances.redact(raw.decode("utf-8", "replace").rstrip("\r\n"), values))
    return proc.wait()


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
    cwd = (copy / args.folder).resolve()
    if not cwd.is_dir() or (cwd != copy and copy not in cwd.parents):
        raise ItmError("%s is not a folder inside %s." % (args.folder, name))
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
    reason = testenv.serial_reason(root, repo, args.folder, command)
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
        code = run(cwd, command, variables, write)
    finally:
        handle.close()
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
