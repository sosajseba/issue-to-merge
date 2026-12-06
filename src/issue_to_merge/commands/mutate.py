"""Mutations: change an exact text of a file, run the test that should catch
it and restore the file, whatever happens. It proves that a test bites: a
mutation that stays green is a case the test does not see.

  itm mutate <spec.json> [--repo DIR] [--limit SECONDS] [--full]

--repo is the repository (or worktree) to mutate, by default the one of the
current folder; the paths of the spec are relative to its root. The spec is
a JSON file:

  {
    "tests": {
      "web": {"folder": "web", "command": "npx vitest run src/x.test.ts"}
    },
    "mutations": [
      {"name": "without the cap", "file": "web/src/x.ts",
       "original": "exact text", "mutated": "other text", "test": "web"}
    ]
  }

"no_compile" (in a test) lists the texts of the output that say the mutated
code did not compile or load. Without the key, itm uses the ones it knows
from Go, vitest, Playwright, TypeScript and Python; with it, those and only
those: a test whose output names them on purpose (the one that proves that
something does not compile) replaces them.

The spec goes in a file, not on the command line: a backslash typed by hand
in a terminal gets lost, and the mutation looks for another text. The
"original" has to appear ONCE in its file, with line breaks written as \\n
even if the file uses CRLF: itm converts the original and the mutated text to
the line ending of the file. A mutation with "newlines": "as-is" does not
convert them: it looks for and writes the texts with their exact breaks, for
tests that look at line endings (a \\n that becomes \\r\\n). Every mutation is
checked before any of them runs.

Before mutating, each test used by the mutations runs once unmutated, and it
has to pass. If one does not (a command that does not start, a variable that
is missing, a test that was already failing), nothing is mutated and its
output is shown: its red would not come from the mutation. A test that skips
itself without its variables passes anyway: its mutations come out GREEN, and
that shows too.

Each mutation is classified:
  RED          the test failed: it catches it
  GREEN        the test passed: it does NOT catch it (explain it or cover it)
  NO COMPILE   the mutated code does not compile or load: not counted as red
  HUNG         it did not finish within the time limit: the process tree is
               killed, and it is not counted as red
  NO CHANGE    the mutated text, converted to the line ending of the file, is
               equal to the original: it would change nothing and does not run
               (a \\n -> \\r\\n in a file with LF; use "newlines": "as-is")

Little goes to the screen, because what is printed gets reread: for a RED,
one line with the first reason of the failure (to see that it failed for the
reason that was sought); for the others, up to 8 lines of the failure; and
the summary. The whole output of every run, the unmutated one included, goes
to a file whose path is printed at the end (in the git folder of the repo,
under itm/outputs/): read it in parts or hand it to a reader. With --full it
also goes whole to the screen.

The test runs through the shell of the system (cmd.exe on Windows) with the
environment of itm: variables it needs go before itm (VAR=value itm mutate
...), not before the command of the spec, because cmd.exe has no such form.
For the same reason a program in the test folder goes with its path
(.\\run.cmd, not run.cmd). A |, &, < or > outside double quotes stops
everything before running: cmd.exe takes it as a pipe, a separator or a
redirection (go test -run A|B runs "B" as another command), and the exit code
would no longer be the test's. Put it inside double quotes (-run "A|B");
single quotes do not count in cmd.exe. Chaining with && is fine: it exits with
the code of the first one that fails.

A go test without -count runs with -count=1, and it is said: the Go cache
does not see a file outside the module that the test reads, and it would
repeat the result of the unmutated run (a false GREEN).

The file is always restored, also on Ctrl+C, and compared byte for byte with
the original; if it is not the same, itm mutate stops and says where the copy
is. Exit code 0 if every mutation came out red, 1 if one did not or if a test
does not pass unmutated.

Only one itm mutate runs at a time on a repository (or worktree): a second
one is refused, and a lock left by a process that no longer exists is
reported with the file to delete. In a repo of a work folder the lock is the
shared one of .itm/locks/ (mutate-<repo>.lock, or mutate-<repo>@<n>.lock for
a worktree): meanwhile itm commit refuses that repo, and the cleanup keeps
its worktree. Outside a work folder it lives in the git folder of the copy
(itm/locks/).

In a repo of a work folder the tests run with its test environment, as with
itm test: the variables of .itm/test-env/<repo>.env (if it has one) and, in a
worktree of a repo declared in catalog/instances.tsv, those of its instance
on top (--instance N must be its own; a worktree without one is refused).
The values never show: they are hidden in the output. Meanwhile it holds the
suite lock of that instance and, if a test of the spec is the whole suite of
a folder of catalog/serial-suites.tsv, the suite-whole lock of the repo: if
another run holds them it is refused, and with --wait [SECONDS] (half an
hour without a number) it waits.

With every mutation red, the run is recorded for itm merge (in the git
configuration of the branch, branch.<name>.itmmutated = the commit) only if
everything is committed on a branch: otherwise what was tested is no commit.
If it will not be recorded, it is said before the first test (and it does not
stop: mutating before the commit is useful to iterate), so as not to wait for
every mutation and run them again after the commit.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

from pathlib import Path

from .. import config, instances, locks, processes, repos, testenv
from ..base import ItmError, info, warn

LIMIT = 300
# The value of "newlines" in a mutation: the texts go with their exact breaks.
NEWLINES_AS_IS = "as-is"
CONFIG_KEY = "itmmutated"

# What says that the mutated code did not get to run: Go, vitest, Playwright,
# TypeScript and Python. The webServer of Playwright builds (tsc -b) before
# the tests: if it does not start, the test did not run and the mutation is
# not counted as caught.
NO_COMPILE = (
    "[build failed]", "[setup failed]", "Transform failed", "Failed to load url",
    "Cannot find module", "SyntaxError", "IndentationError",
    "config.webServer was not able to start", "error TS",
)

MAX_LINES = 8
# The lines that explain a failure: the test that failed and its message (Go,
# vitest, Python and unittest).
FAILURE_LINE = re.compile(
    r"^\s*--- FAIL|^\s+\S+\.go:\d+:|^\s*(×|✗)|^\s*FAIL\s|^(FAIL|ERROR): |AssertionError|Error:"
    r"|^\s*(Expected|Received)\b"
)
# Output files kept per repository: older ones are deleted.
KEPT_OUTPUTS = 20

# go test at the start of the command, after a space or a separator, or with
# the path of the binary.
GO_TEST = re.compile(r"(?<![\w.-])go(?:\.exe)?\s+test(?=\s|$)")


def configure(parser):
    parser.add_argument("spec", help="JSON file with the tests and the mutations")
    parser.add_argument("--repo", default=".", metavar="DIR",
                        help="the repository or worktree to mutate (default: the one of the current folder)")
    parser.add_argument("--limit", type=int, default=LIMIT, metavar="SECONDS",
                        help="seconds per test before calling it hung (default %d)" % LIMIT)
    parser.add_argument("--full", action="store_true",
                        help="also show the whole output of every run, besides saving it to the file")
    parser.add_argument("--instance", type=instances.number,
                        help="run the tests against that instance of the local environment (1 to 9; without it, "
                             "the copy's own)")
    parser.add_argument("--wait", nargs="?", type=locks.wait_seconds, const=locks.DEFAULT_WAIT, default=0,
                        metavar="SECONDS", help="with the suite held by another run, wait for it up to that limit "
                                                "(without a number, %d)" % locks.DEFAULT_WAIT)


# --- git, always with a list of arguments

def _git(args):
    """(exit code, stdout stripped). An exit code that is not 0 is not an
    error here: the caller decides."""
    try:
        result = subprocess.run(["git"] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
    except OSError as error:
        raise ItmError("git could not run: %s." % (error.strerror or error))
    return result.returncode, result.stdout.decode("utf-8", "replace").strip()


def repo_root(path):
    """The root of the working copy that holds `path`, or ItmError: itm mutate
    works on a git repository (it records the run on its branch)."""
    if not os.path.isdir(path):
        raise ItmError("%s is not a folder." % path)
    code, out = _git(["-C", path, "rev-parse", "--show-toplevel"])
    if code or not out:
        raise ItmError("%s is not inside a git repository." % path)
    return os.path.realpath(out)


def git_dir(root):
    """The git folder of this working copy (a worktree has its own)."""
    code, out = _git(["-C", root, "rev-parse", "--absolute-git-dir"])
    if code or not out:
        raise ItmError("The git folder of %s could not be found." % root)
    return os.path.normpath(out)


def not_recorded_warning(root):
    """What is said before the first test if the run will not be recorded for
    itm merge (the same condition checked at the end), or None. It does not
    stop: mutating before the commit is useful to iterate."""
    _, branch = _git(["-C", root, "symbolic-ref", "--quiet", "--short", "HEAD"])
    if not branch:
        return "HEAD has no branch: the mutations will run, but they are not recorded for itm merge."
    _, dirty = _git(["-C", root, "status", "--porcelain", "--untracked-files=no"])
    if dirty:
        return ("there are uncommitted changes: the mutations will run, but they are not recorded for itm merge. "
                "If this is the run for the pull request, commit first.")
    return None


def _record(root):
    _, branch = _git(["-C", root, "symbolic-ref", "--quiet", "--short", "HEAD"])
    _, dirty = _git(["-C", root, "status", "--porcelain", "--untracked-files=no"])
    if not branch or dirty:
        info("not recorded for itm merge: %s" % ("there are uncommitted changes" if branch else "HEAD has no branch"))
        return
    code, head = _git(["-C", root, "rev-parse", "HEAD"])
    if code or not head:
        raise ItmError("HEAD could not be read: the run is not recorded.")
    code, _ = _git(["-C", root, "config", "--local", "branch.%s.%s" % (branch, CONFIG_KEY), head])
    if code:
        raise ItmError("The run could not be recorded in the git configuration of %s." % branch)
    info("recorded for itm merge: mutations red on %s (%s)" % (head[:12], branch))


# --- the lock: one itm mutate at a time per working copy

# The name of the lock of a working copy outside any work folder: its lock
# lives in its own git folder.
OUTSIDE_NAME = "repo"


def lock_place(root, folder):
    """(work folder, name, where) of the mutate lock of the working copy
    `root`, whose git folder is `folder`. A repo of a work folder (repos/<repo>
    or the worktree <repo>@<n>) shares the lock of the work folder, in
    .itm/locks/: while it is held, itm commit refuses that repo and the
    cleanup keeps its worktree. Any other repo takes it in its git folder."""
    work = config.find_root(root)
    if work is not None and repos.child_of(work, root):
        return work, repos.display_name(work, root), None
    return None, OUTSIDE_NAME, os.path.join(folder, "itm", "locks")


def lock(root, folder):
    """The mutate lock of the working copy: a second run is refused, and a
    lock left by a process that no longer exists is reported with the file
    to delete (locks.py)."""
    work, name, where = lock_place(root, folder)
    return locks.take(work, name, "mutate", what="another itm mutate", where=where)


# --- the test environment and the instance

class _Both:
    """Two context managers, the first taken first and released last."""

    def __init__(self, first, second):
        self.first, self.second = first, second

    def __enter__(self):
        self.first.__enter__()
        try:
            self.second.__enter__()
        except BaseException:
            self.first.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        try:
            self.second.__exit__(*exc)
        finally:
            self.first.__exit__(*exc)
        return False


def environment(root, folder, spec, args):
    """(variables, locks) of the run. In a repo of a work folder: its test
    environment (.itm/test-env/<repo>.env, if it has one), with the copy's
    instance on top, and the suite locks of itm test (testenv.py): one run of
    tests at a time per instance, and a whole suite listed in
    catalog/serial-suites.tsv one at a time per repo. Outside a work folder,
    none: --instance is refused there."""
    work, name, _ = lock_place(root, folder)
    if work is None:
        if args.instance is not None:
            raise ItmError("--instance goes with a repo of a work folder: %s is not one." % root)
        return {}, testenv.whole_suite_lock(None, None, [], "")
    repo = testenv.repo_of(name)
    variables = testenv.read(work, repo)
    if variables is not None:
        info("with the test environment of %s: %d variable(s)" % (repo, len(variables)))
    variables, n = testenv.with_instance(work, Path(root), name, variables, args.instance)
    if n:
        info("against instance %d of %s" % (n, name))
    used = {m.get("test") for m in spec.get("mutations") or []}
    reasons = [testenv.serial_reason(work, repo, testenv.relative_folder(root, t.get("folder", ".")), t["command"])
               for name_, t in spec["tests"].items() if name_ in used]
    return variables, _Both(testenv.whole_suite_lock(work, repo, reasons, "itm mutate", args.wait),
                            testenv.suite_lock(work, repo, n, "itm mutate", args.wait))


# --- the output file

def new_output(folder):
    """A new file for the whole output of a run, in <git folder>/itm/outputs/.
    Before creating it, the oldest ones are deleted: with the new one,
    KEPT_OUTPUTS remain."""
    os.makedirs(folder, exist_ok=True)
    old = sorted((os.path.join(folder, name) for name in os.listdir(folder) if name.endswith(".log")),
                 key=os.path.getmtime)
    for path in old[:max(0, len(old) - KEPT_OUTPUTS + 1)]:
        try:
            os.unlink(path)
        except OSError:
            pass
    base = "mutate-%s" % time.strftime("%Y%m%d-%H%M%S")
    path, n = os.path.join(folder, base + ".log"), 2
    while os.path.exists(path):
        path, n = os.path.join(folder, "%s-%d.log" % (base, n)), n + 1
    return path, open(path, "w", encoding="utf-8", newline="\n")


# --- the spec

def loose_operators(command):
    """The |, &, < and > outside double quotes, which cmd.exe takes as a pipe,
    a separator or a redirection. && does not count: it chains and exits with
    the code of the first one that fails, in cmd.exe and in sh."""
    loose, inside, i = [], False, 0
    while i < len(command):
        char = command[i]
        if char == '"':
            inside = not inside
        elif not inside and command.startswith("&&", i):
            i += 2
            continue
        elif not inside and char in "|&<>" and char not in loose:
            loose.append(char)
        i += 1
    return loose


def without_cache(command):
    """(command, changed): a go test without -count runs with -count=1."""
    if "-count" in command or not GO_TEST.search(command):
        return command, False
    return GO_TEST.sub(lambda m: m.group(0) + " -count=1", command), True


def read_spec(path):
    """The spec, validated: a missing key or a wrong type stops before
    anything is touched."""
    try:
        with open(path, encoding="utf-8") as handle:
            spec = json.load(handle)
    except OSError as error:
        raise ItmError("The spec %s could not be read: %s" % (path, error.strerror or error))
    except ValueError as error:
        raise ItmError("The spec %s is not valid JSON: %s" % (path, error))
    if not isinstance(spec, dict):
        raise ItmError("The spec has to be a JSON object.")
    tests, mutations = spec.get("tests"), spec.get("mutations")
    if not isinstance(tests, dict) or not tests:
        raise ItmError("The spec needs \"tests\": an object with at least one test.")
    for name, test in tests.items():
        if not isinstance(test, dict) or not isinstance(test.get("command"), str) or not test["command"].strip():
            raise ItmError("The test %s needs a \"command\"." % name)
        if not isinstance(test.get("folder", "."), str):
            raise ItmError("The \"folder\" of the test %s has to be a text." % name)
        no_compile = test.get("no_compile", [])
        if not isinstance(no_compile, list) or not all(isinstance(mark, str) for mark in no_compile):
            raise ItmError("\"no_compile\" of the test %s has to be a list of texts." % name)
    if not isinstance(mutations, list) or not mutations:
        raise ItmError("The spec needs \"mutations\": a list with at least one.")
    for i, m in enumerate(mutations, 1):
        if not isinstance(m, dict):
            raise ItmError("The mutation %d is not an object." % i)
        for key in ("name", "file", "original", "mutated", "test"):
            if not isinstance(m.get(key), str) or (key != "mutated" and not m[key]):
                raise ItmError("The mutation %d needs \"%s\" (a text)." % (i, key))
        if m["test"] not in tests:
            raise ItmError("The mutation %s uses the test %s, which the spec does not define." % (m["name"], m["test"]))
        if m["original"] == m["mutated"]:
            raise ItmError("The mutation %s changes nothing: original and mutated are equal." % m["name"])
        if m.get("newlines", NEWLINES_AS_IS) != NEWLINES_AS_IS:
            raise ItmError("\"newlines\" of the mutation %s can only be \"%s\"." % (m["name"], NEWLINES_AS_IS))
    return spec


def _inside(root, relative):
    """The absolute path of `relative`, which has to stay inside the root."""
    root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, relative))
    if os.path.commonpath([root, path]) != root:
        raise ItmError("%s is outside the repository." % relative)
    return path


def _with_newlines(text, newline):
    return text.replace("\r\n", "\n").replace("\n", newline)


def _prepare(root, spec):
    """Each mutation with its file and its texts in the line ending of the
    file. If one does not apply, or a test folder does not exist, none runs."""
    ready, errors = [], []
    for name, test in spec["tests"].items():
        try:
            if not os.path.isdir(_inside(root, test.get("folder", "."))):
                errors.append("the folder of the test %s does not exist" % name)
        except ItmError as error:
            errors.append("the test %s: %s" % (name, error))
        loose = loose_operators(test["command"])
        if loose:
            errors.append("the test %s has %s outside double quotes: on Windows, cmd.exe takes it as a pipe, a "
                          "separator or a redirection, and the exit code is no longer the test's. Put it inside "
                          "double quotes (-run \"A|B\")" % (name, " ".join(loose)))
    for m in spec["mutations"]:
        try:
            path = _inside(root, m["file"])
            with open(path, "rb") as handle:
                text = handle.read().decode("utf-8")
        except ItmError as error:
            errors.append("%s: %s" % (m["name"], error))
            continue
        except (OSError, UnicodeDecodeError) as error:
            errors.append("%s: %s could not be read (%s)" % (m["name"], m["file"], error))
            continue
        if m.get("newlines") == NEWLINES_AS_IS:
            original, mutated = m["original"], m["mutated"]
        else:
            newline = "\r\n" if "\r\n" in text else "\n"
            original, mutated = _with_newlines(m["original"], newline), _with_newlines(m["mutated"], newline)
        times = text.count(original)
        if times != 1:
            errors.append("%s: the original appears %d times in %s, and it has to appear once"
                          % (m["name"], times, m["file"]))
            continue
        ready.append(dict(m, path=path, original=original, mutated=mutated, no_change=original == mutated))
    if errors:
        raise ItmError("No mutation was run:\n  " + "\n  ".join(errors))
    return ready


# --- running a test

def run_test(cwd, command, limit, variables=None):
    """(exit code, output, hung). The command goes through the shell: it is a
    text of the spec, with whatever it needs (npx, go, variables).

    Each run gives Python its own empty bytecode folder (PYTHONPYCACHEPREFIX):
    Python trusts a .pyc if the source has the same size and the same time to
    the second, and a mutation such as "a + b" -> "a - b" meets both if it
    lands in the same second as the previous run. With the old .pyc the test
    runs the unmutated code and comes out a false GREEN. This way the
    __pycache__ folders of the repository are not touched either."""
    extra = processes.apart()
    pyc = tempfile.mkdtemp(prefix="itm-mutate-pyc-")
    try:
        env = dict(os.environ, **(variables or {}))
        env["PYTHONPYCACHEPREFIX"] = pyc
        process = subprocess.Popen(command, cwd=cwd, shell=True, stdin=subprocess.DEVNULL, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **extra)
        try:
            # In slices: on Windows a CTRL_BREAK is only noticed between them.
            deadline = time.monotonic() + limit
            while True:
                try:
                    output, _ = process.communicate(timeout=max(0.01, min(0.5, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
            return process.returncode, _shown(output, variables), False
        except subprocess.TimeoutExpired:
            processes.kill_tree(process.pid)
            output, _ = process.communicate()
            return None, _shown(output, variables), True
        except KeyboardInterrupt:
            processes.kill_tree(process.pid)
            process.communicate()
            raise
    finally:
        shutil.rmtree(pyc, ignore_errors=True)


def _shown(output, variables):
    """The output of a test without the values of its environment."""
    return instances.redact(output.decode("utf-8", "replace"), list((variables or {}).values()),
                            testenv.always_hidden(variables))


def classify(code, output, hung, no_compile=None):
    if hung:
        return "HUNG"
    marks = NO_COMPILE if no_compile is None else tuple(no_compile)
    if any(mark in output for mark in marks):
        return "NO COMPILE"
    return "RED" if code != 0 else "GREEN"


def failure_lines(output, maximum=MAX_LINES):
    """The lines that explain a failure, without repeating, up to `maximum`."""
    lines, seen = [], set()
    for line in output.splitlines():
        short = line.rstrip().strip()[:200]
        if short and len(lines) < maximum and FAILURE_LINE.search(line.rstrip()) and short not in seen:
            seen.add(short)
            lines.append(short)
    return lines


def _whole(output, show):
    for line in output.splitlines():
        show("      | " + line.rstrip())


def _why(output):
    """Why a test does not pass unmutated: the failure lines and the end of
    the output, which is where the error of a command that does not start, or
    of code that does not compile, stays."""
    lines = failure_lines(output)
    for line in [l.strip()[:200] for l in output.splitlines() if l.strip()][-MAX_LINES:]:
        if line not in lines:
            lines.append(line)
    return lines


def _baseline(root, spec, mutations, limit, show, full=False, save=None, variables=None):
    """Each test used by the mutations runs once unmutated, and it has to
    pass. One that does not would give RED to every mutation without proving
    anything: if one does not pass, nothing is mutated."""
    errors = []
    for name in dict.fromkeys(m["test"] for m in mutations):
        test = spec["tests"][name]
        code, output, hung = run_test(_inside(root, test.get("folder", ".")), test["command"], limit, variables)
        if save:
            save("unmutated: test %s" % name, output)
        if full:
            _whole(output, show)
        if hung:
            errors.append("the test %s did not finish in %d seconds" % (name, limit))
        elif code != 0:
            reason = "".join("\n      " + line for line in _why(output)) or " (no output)"
            errors.append("the test %s exits with %s:%s" % (name, code, reason))
        else:
            show("Unmutated, the test %s passes." % name)
    if errors:
        raise ItmError("No mutation was run: unmutated, the tests have to pass, and if they do not, their red "
                       "does not come from the mutation.\n  " + "\n  ".join(errors))


def _mutate(root, m, test, limit, variables=None):
    path = m["path"]
    with open(path, "rb") as handle:
        original = handle.read()
    text = original.decode("utf-8")
    # The copy on disk is for the extreme case: if the process dies without
    # reaching the finally, the original is still there.
    copy = tempfile.NamedTemporaryFile(prefix="itm-mutate-", suffix="-" + os.path.basename(path), delete=False)
    copy.write(original)
    copy.close()
    try:
        with open(path, "wb") as handle:
            handle.write(text.replace(m["original"], m["mutated"], 1).encode("utf-8"))
        code, output, hung = run_test(_inside(root, test.get("folder", ".")), test["command"], limit, variables)
    finally:
        with open(path, "wb") as handle:
            handle.write(original)
        with open(path, "rb") as handle:
            restored = handle.read() == original
        if not restored:
            raise ItmError("%s WAS NOT RESTORED: the original is in %s." % (m["file"], copy.name))
        os.unlink(copy.name)
    return classify(code, output, hung, test.get("no_compile")), failure_lines(output), output


def _go_without_cache(spec, show):
    """The spec with every go test without -count turned into -count=1."""
    tests = {}
    for name, test in spec["tests"].items():
        command, changed = without_cache(test["command"])
        if changed:
            show("The test %s runs go test without cache (-count=1): the cache does not see a file outside the "
                 "module, and it would repeat the unmutated result." % name)
        tests[name] = dict(test, command=command)
    return dict(spec, tests=tests)


def run(root, spec, limit=LIMIT, show=info, full=False, save=None, variables=None):
    """Run the mutations of the spec on the root and return a list with the
    name, the state and the failure lines of each one. Before, each test runs
    once unmutated (_baseline). `save(title, output)` gets the whole output
    of every run; on screen a RED takes one line, and with `full` every
    output also goes whole."""
    mutations = _prepare(root, spec)
    spec = _go_without_cache(spec, show)
    _baseline(root, spec, [m for m in mutations if not m["no_change"]], limit, show, full, save, variables)
    results = []
    for m in mutations:
        if m["no_change"]:
            # Running it would give GREEN, and it would read as a case the test does not see.
            results.append({"name": m["name"], "state": "NO CHANGE", "lines": []})
            show("== %s: NO CHANGE (converted to the line ending of %s, the mutated text is equal to the "
                 "original; to change the line breaks, \"newlines\": \"%s\")" % (m["name"], m["file"], NEWLINES_AS_IS))
            continue
        state, lines, output = _mutate(root, m, spec["tests"][m["test"]], limit, variables)
        results.append({"name": m["name"], "state": state, "lines": lines})
        if save:
            save("%s: %s" % (m["name"], state), output)
        if state == "RED" and lines and not full:
            show("== %s: RED (%s)" % (m["name"], lines[0]))
            continue
        show("== %s: %s" % (m["name"], state))
        if full:
            _whole(output, show)
            continue
        for line in lines:
            show("      " + line)
    _summary(results, show)
    return results


def _summary(results, show):
    count = {}
    for r in results:
        count[r["state"]] = count.get(r["state"], 0) + 1
    line = "\n%d mutations: %d red, %d green, %d do not compile, %d hung" % (
        len(results), count.get("RED", 0), count.get("GREEN", 0), count.get("NO COMPILE", 0), count.get("HUNG", 0))
    if count.get("NO CHANGE"):
        line += ", %d do not change" % count["NO CHANGE"]
    show(line + ".")
    others = [r for r in results if r["state"] != "RED"]
    if others:
        show("Not caught, to explain or cover:")
        for r in others:
            show("  %s (%s)" % (r["name"], r["state"]))


def execute(args):
    if args.limit < 1:
        raise ItmError("--limit has to be 1 second or more.")
    # Line by line: an output redirected to a file shows the progress.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    root = repo_root(args.repo)
    spec = read_spec(args.spec)
    folder = git_dir(root)
    warning = not_recorded_warning(root)
    if warning:
        warn(warning)
    variables, suites = environment(root, folder, spec, args)
    results = []
    # The suites first: waiting for them does not hold the mutate lock, which
    # stops itm commit and the cleanup of this copy.
    with suites, lock(root, folder):
        path, handle = new_output(os.path.join(folder, "itm", "outputs"))

        def save(title, output):
            handle.write("==== %s\n%s\n" % (title, output.replace("\r\n", "\n").rstrip("\n")))
            handle.flush()

        try:
            # A SIGTERM, or a CTRL_BREAK on Windows (the autopilot cutting a
            # session), restores the file as Ctrl+C does.
            with processes.interrupts_raise():
                results = run(root, spec, args.limit, full=args.full, save=save, variables=variables)
        except KeyboardInterrupt:
            info("\nInterrupted. If a mutation was in progress, its file was restored.")
            return 130
        finally:
            handle.close()
            info("Whole output: %s" % path)
    all_red = bool(results) and all(r["state"] == "RED" for r in results)
    if all_red:
        _record(root)
    return 0 if all_red else 1
