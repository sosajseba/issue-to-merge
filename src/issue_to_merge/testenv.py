"""The local test environment of a repo, and which runs of its tests may go at
the same time.

The test environment: the variables its tests need (the database, the
buckets, the mail server of the local environment), in a file of the
person, .itm/test-env/<repo>.env, one KEY=value per line. It is not versioned
and the agent neither writes nor reads it: itm reads it inside its process,
passes it to the tests and never prints it. Written on a command line, an
agent tool would take those values for credentials; without them, tests that
need a database are skipped, and skipping is not passing.

With an instance (instances.py), the variables of
`<script> --instance N --env` go on top: its database, its buckets and its
ports win over the default ones.

Locks (locks.py), so that two runs do not step on each other's data:

  suite         one test run at a time per instance: the lock of the repo
                for the default environment, <repo>-instance<N> for an
                instance. Two worktrees with different instances run at once.
  suite-whole   a whole suite of a folder listed in catalog/serial-suites.tsv
                runs one at a time per repo, even across instances: what an
                instance does not isolate (roles of a database server, a
                global queue) still collides there. The row says why.

A whole suite is a command that runs in the listed folder, inside it or above
it, and is not a single-test filter: `go test -run`, `pytest -k` or a pytest
node id (`path::test`), `jest`/`vitest` with `-t` or `--testNamePattern`.
Anything else counts as the whole suite: the check fails closed.
"""
import os
import re
import shlex
from pathlib import Path, PurePosixPath

from . import instances, locks
from .base import ItmError
from .config import STATE_DIR
from .repos import REPO_NAME_RE, WORKTREE_NAME_RE

SERIAL_SUITES = "catalog/serial-suites.tsv"
_LINE = re.compile(r"^(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.*)$")
# What separates one command from another in a shell line, outside quotes.
_SEPARATORS = "();<>|&"


def path(root, repo):
    return Path(root) / STATE_DIR / "test-env" / ("%s.env" % repo)


def read(root, repo):
    """The variables of the repo's test environment, or None without the
    file. A line that is not KEY=value is an error that says which line,
    without showing it."""
    source = path(root, repo)
    if not source.is_file():
        return None
    try:
        text = source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s cannot be read: %s." % (source, type(error).__name__))
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue
        m = _LINE.match(clean)
        if not m:
            raise ItmError("Line %d of %s is not KEY=value (it is not shown)." % (number, source))
        value = m.group("value").strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[m.group("key")] = value
    return values


# --- the instance of a copy -------------------------------------------------

def repo_of(name):
    m = WORKTREE_NAME_RE.match(name)
    return m.group("repo") if m else name


def with_instance(root, copy_dir, name, variables, requested=None):
    """(variables, n): the test environment with the copy's instance on top,
    if the repo is declared in catalog/instances.tsv. Without a declaration,
    the copy runs with the default environment and --instance is refused."""
    repo = repo_of(name)
    declaration = instances.load(root).get(repo)
    if declaration is None:
        if requested is not None:
            raise ItmError("%s has no instances: it is not declared in %s." % (repo, instances.DECLARATIONS))
        return dict(variables or {}), 0
    n = instances.choose(root, name, requested)
    merged = dict(variables or {})
    if n:
        merged.update(instances.env(copy_dir, name, declaration, n))
    return merged, n


def suite_lock_name(repo, n):
    """The name of the suite lock: one per instance."""
    return repo if not n else "%s-instance%d" % (repo, n)


def suite_lock(root, repo, n, what, wait=0):
    return locks.take(root, suite_lock_name(repo, n), "suite", what=what, wait=wait)


# --- suites that run one at a time ------------------------------------------

def _parts(folder):
    return tuple(p for p in PurePosixPath(os.path.normpath(folder.replace("\\", "/")).replace("\\", "/")).parts
                 if p != ".")


def load_serial(root):
    """{repo: [(folder, reason)]} from catalog/serial-suites.tsv: three columns
    separated by TAB (repo, folder and reason), with comments (#) and blank
    lines. Without the file, none. Fails closed (ItmError): a row without its
    three columns, a repo that is not a name or a folder outside the repo."""
    source = Path(root) / SERIAL_SUITES
    if not source.exists():
        return {}
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s cannot be read: %s" % (SERIAL_SUITES, error))
    table = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        where = "%s:%d" % (SERIAL_SUITES, number)
        if len(cols) != 3 or not all(cols):
            raise ItmError("%s: three columns separated by TAB are required: repo, folder and reason" % where)
        repo, folder, reason = cols
        if not REPO_NAME_RE.match(repo) or repo in (".", ".."):
            raise ItmError("%s: %r is not a repo name" % (where, repo))
        if folder.startswith(("/", "\\")) or ":" in folder or ".." in _parts(folder):
            raise ItmError("%s: the folder %r has to be relative to the root of the repo" % (where, folder))
        table.setdefault(repo, []).append((folder, reason))
    return table


def _segments(command):
    """The words of each command of a shell line, or None if it cannot be
    read."""
    try:
        lexer = shlex.shlex(command.replace("\n", ";"), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    segments, current = [], []
    for token in tokens:
        if token and all(c in _SEPARATORS for c in token):
            segments.append(current)
            current = []
        else:
            current.append(token)
    return [words for words in segments + [current] if words]


def _filters(words):
    """True if these words are one test runner with a single-test filter."""
    names = [os.path.basename(w.replace("\\", "/")).lower() for w in words]
    for i, name in enumerate(names):
        rest = words[i + 1:]
        if name in ("go", "go.exe") and names[i + 1:i + 2] == ["test"]:
            return any(w in ("-run", "--run", "-test.run") or w.startswith(("-run=", "--run=", "-test.run="))
                       for w in rest)
        if name in ("pytest", "py.test") or (name == "-m" and names[i + 1:i + 2] == ["pytest"]):
            return any(w == "-k" or w.startswith("-k") or "::" in w for w in rest)
        if name in ("jest", "vitest"):
            return any(w in ("-t", "--testNamePattern") or w.startswith(("-t=", "--testNamePattern="))
                       for w in rest)
    return False


def single_test(command):
    """True if every command of the line (a shell line, or an argv list) is a
    test runner with a single-test filter. Anything else, or a line that
    cannot be read, is a whole suite."""
    line = command if isinstance(command, str) else " ".join(shlex.quote(w) for w in command)
    segments = _segments(line)
    return bool(segments) and all(_filters(words) for words in segments)


def serial_reason(root, repo, folder, command):
    """The reason, if the command runs the whole suite of a listed folder of
    the repo (in that folder, inside it or above it); otherwise None."""
    rows = load_serial(root).get(repo)
    if not rows or single_test(command):
        return None
    here = _parts(folder)
    for listed, reason in rows:
        mark = _parts(listed)
        short = min(len(here), len(mark))
        if here[:short] == mark[:short]:
            return reason
    return None


class _Nothing:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def whole_suite_lock(root, repo, reasons, what, wait=0):
    """The suite-whole lock of the repo if there is a reason (a listed suite
    runs whole); otherwise one that takes nothing."""
    reasons = [r for r in reasons if r]
    if not reasons:
        return _Nothing()
    return locks.take(root, repo, "suite-whole", what=what, reason=reasons[0], wait=wait)
