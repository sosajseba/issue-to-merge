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
                for the default environment, <repo>@instance<N> for an
                instance. Two worktrees with different instances run at once.
  wholesuite    a whole suite of a folder listed in catalog/serial-suites.tsv
                (or in the repo's own .itm/catalog/serial-suites.tsv)
                runs one at a time per repo, even across instances: what an
                instance does not isolate (roles of a database server, a
                global queue) still collides there. The row says why.

A whole suite is a command that runs in the listed folder, inside it or above
it, and is not a single-test filter: `go test -run`, `pytest -k` or a pytest
node id (`path::test`, not the value of --deselect or --ignore),
`jest`/`vitest` with `-t` or `--testNamePattern`. A filter that matches
everything (empty, ".", ".*") is none, and a line with a command inside
another (backticks, $(...)) cannot be read. Anything else counts as the
whole suite: the check fails closed.

Values of the test environment are hidden in what is shown: those long
enough to be a secret, and those of a sensitive name (PASSWORD, TOKEN, KEY...)
whatever their length.
"""
import os
import re
import shlex
from pathlib import Path, PurePosixPath

from . import instances, locks, repocatalog
from .base import ItmError
from .config import STATE_DIR
from .repos import REPO_NAME_RE, WORKTREE_NAME_RE

SERIAL_SUITES = "catalog/serial-suites.tsv"
# A variable with one of these in its name is hidden whatever the length of
# its value (from MIN_SENSITIVE characters): a short password is still one.
SENSITIVE_NAME = re.compile(r"PASS|PWD|SECRET|TOKEN|KEY|CREDENTIAL|AUTH|PRIVATE", re.IGNORECASE)
MIN_SENSITIVE = 3
# Locks of a whole suite: a kind no repo name can collide with.
WHOLE_KIND = "wholesuite"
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


def always_hidden(variables):
    """The values hidden whatever their length: those of a sensitive name."""
    return [v for k, v in (variables or {}).items() if SENSITIVE_NAME.search(k) and len(v) >= MIN_SENSITIVE]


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
    """The name of the suite lock: one per instance. "@instance" cannot be a
    repo name nor a worktree (<repo>@<digits>): no collision."""
    return repo if not n else "%s@instance%d" % (repo, n)


def suite_lock(root, repo, n, what, wait=0):
    return locks.take(root, suite_lock_name(repo, n), "suite", what=what, wait=wait)


# --- suites that run one at a time ------------------------------------------

def _parts(folder):
    return tuple(p for p in PurePosixPath(os.path.normpath(folder.replace("\\", "/")).replace("\\", "/")).parts
                 if p != ".")


def load_serial(root):
    """{repo: [(folder, reason)]} from catalog/serial-suites.tsv and from the
    .itm/catalog/serial-suites.tsv that each clone in repos/ carries for
    itself (repocatalog), both together: three columns separated by TAB
    (repo, folder and reason; a repo's own without the repo), with comments
    (#) and blank lines. Without either, none. Fails closed (ItmError): a file
    that cannot be read, a row without its columns, a repo that is not a
    name or a folder outside the repo."""
    sources = [(None, SERIAL_SUITES, repocatalog.read(Path(root) / SERIAL_SUITES, SERIAL_SUITES))]
    sources += repocatalog.of_clones(root, SERIAL_SUITES)
    table = {}
    for own, label, text in sources:
        for number, cols in repocatalog.rows(text or "", repo=own):
            where = "%s:%d" % (label, number)
            if len(cols) != 3 or not all(cols):
                raise ItmError("%s: %s" % (where, "two columns separated by TAB are required: folder and reason"
                                           if own else "three columns separated by TAB are required: repo, "
                                           "folder and reason"))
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


# A filter that matches everything is no filter.
_MATCHES_ALL = ("", ".", ".*", "^.*$", "*")
# pytest options whose value is a path or a node id, not a selection.
_PYTEST_VALUE_OPTIONS = ("--deselect", "--ignore", "--ignore-glob", "--rootdir", "-c", "-p", "--confcutdir",
                         "--basetemp", "-o", "--override-ini")


def _option_value(words, names):
    """The values given to any of the options `names` (-o v, -o=v)."""
    values = []
    for i, w in enumerate(words):
        for name in names:
            if w == name and i + 1 < len(words):
                values.append(words[i + 1])
            elif w.startswith(name + "="):
                values.append(w[len(name) + 1:])
    return values


def _real(values):
    return bool(values) and all(v.strip() not in _MATCHES_ALL for v in values)


def _filters(words):
    """True if these words are one test runner with a single-test filter that
    does not match everything."""
    names = [os.path.basename(w.replace("\\", "/")).lower() for w in words]
    for i, name in enumerate(names):
        rest = words[i + 1:]
        if name in ("go", "go.exe") and names[i + 1:i + 2] == ["test"]:
            return _real(_option_value(rest, ("-run", "--run", "-test.run")))
        if name in ("pytest", "py.test") or (name == "-m" and names[i + 1:i + 2] == ["pytest"]):
            if name == "-m":
                rest = rest[1:]
            keywords = _option_value(rest, ("-k",)) + [w[2:] for w in rest if w.startswith("-k") and len(w) > 2
                                                       and not w.startswith("-k=")]
            nodes = [w for j, w in enumerate(rest) if "::" in w and not w.startswith("-")
                     and not (j and rest[j - 1] in _PYTEST_VALUE_OPTIONS)]
            return _real(keywords) or bool(nodes)
        if name in ("jest", "vitest"):
            return _real(_option_value(rest, ("-t", "--testNamePattern")))
    return False


def single_test(command):
    """True if every command of the line (a shell line, or an argv list) is a
    test runner with a single-test filter. Anything else, or a line that
    cannot be read, is a whole suite."""
    line = command if isinstance(command, str) else " ".join(shlex.quote(w) for w in command)
    if isinstance(command, str) and ("`" in line or "$(" in line):
        return False  # a command inside another one: it cannot be read
    segments = _segments(line)
    return bool(segments) and all(_filters(words) for words in segments)


def relative_folder(copy, folder):
    """The folder where a command runs, relative to the copy, as it really
    is: resolved (links, ..) and inside the copy, or ItmError."""
    copy = Path(os.path.realpath(str(copy)))
    target = Path(os.path.realpath(str(copy / folder)))
    if target != copy and copy not in target.parents:
        raise ItmError("%s is not a folder inside %s." % (folder, copy.name))
    return target.relative_to(copy).as_posix() if target != copy else "."


def serial_reason(root, repo, folder, command):
    """The reason, if the command runs the whole suite of a listed folder of
    the repo (in that folder, inside it or above it); otherwise None.
    `folder` is relative to the copy and already resolved (relative_folder);
    the comparison does not tell case apart, as the file system of Windows
    and macOS does not."""
    rows = load_serial(root).get(repo)
    if not rows or single_test(command):
        return None
    here = tuple(p.lower() for p in _parts(folder))
    for listed, reason in rows:
        mark = tuple(p.lower() for p in _parts(listed))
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
    return locks.take(root, repo, WHOLE_KIND, what=what, reason=reasons[0], wait=wait)
