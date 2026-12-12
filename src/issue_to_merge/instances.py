"""Instances of the local environment: the number with which several copies of
a repo (its worktrees per issue) prepare, run their tests and come up at the
same time on one machine without sharing a database, buckets or ports.

The repo does the work; issue-to-merge chooses, keeps and passes the number.
The contract (docs/instances.md):

  catalog/instances.tsv declares the repo (or the repo itself, in its own
  .itm/catalog/instances.tsv, without the first column: repocatalog.py):
  three columns separated by TAB,
  repo, script (a path inside the repo) and the variable of the URL of its
  app ("-" if it has none; several apps, such as an app and a console, go
  separated by commas, APP,CONSOLE, the first one the default), and an
  optional fourth, the seed input: "psql"
  (--seed hands the file to psql, and itm seed checks it first) or "other"
  (the script reads it some other way and checks it itself). Without it,
  itm seed refuses. A repo that is not there has no instances.

  <script> --instance N --prepare   create, migrate and seed instance N
  <script> --instance N --env       print KEY=value lines for instance N
  <script> --instance N --remove    delete everything of instance N; it
                                    succeeds when there is nothing to delete
  <script> --instance N --seed      optional: apply what comes on stdin
  <script> --instance N --up|--down|--status
                                    optional, for itm verify: bring the
                                    environment up, down, or say if it is up
                                    (0), down (3) or anything else

N goes from 1 to 9; 0 is the default environment, the one of the clone. A
script that ends in .sh runs with bash, one that ends in .py with the Python
that runs itm, and any other directly. It runs in the copy of the repo.

The number of a copy is kept by itm, in .itm/instances/<repo>-<n> of the work
folder: the copy (<repo>@<issue>) and its state, reserved or prepared. The
repo keeps nothing in the worktree, so the cleanup can remove it. A
reservation is chosen and written under the lock instance-<repo>: two
sessions that reserve at once never get the same number. It is valid while
its worktree exists; otherwise the next reservation takes its number back
(and its prepare starts with a --remove of whatever was left).

The values of --env are read inside the process and never printed: a
database URL carries a user and a password.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import locks, repocatalog
from .base import ItmError
from .config import STATE_DIR
from .repos import REPO_NAME_RE, WORKTREE_NAME_RE, worktree_dir

DECLARATIONS = "catalog/instances.tsv"
MAXIMUM = 9
RESERVED, PREPARED = "reserved", "prepared"
# The values of the fourth column: what --seed does with the file.
SEED_PSQL, SEED_OTHER = "psql", "other"
SEED_INPUTS = (SEED_PSQL, SEED_OTHER)
# The lock kind held on a copy (<repo>@<n>) while its instance is prepared or
# removed: the cleanup does not remove a worktree that holds it.
PREPARING_LOCK = "instance-prepare"
# The wait for the lock of a reservation: it is held while a few files are
# read, not while an instance is prepared.
RESERVE_WAIT = 60
# A value shorter than this is not hidden in an output: a user name like
# "demo" would hide every path that has it. itm never prints them anyway.
MIN_HIDDEN = 8
# Seconds each call of the script may take before it is stopped: a hung call
# (a database server that does not answer) must not hang itm, nor the
# cleanup that runs --remove.
TIMEOUTS = {"--env": 120, "--remove": 900, "--prepare": 3600, "--seed": 1800, "--status": 60, "--up": 1800,
            "--down": 300}
HIDDEN_LINE = "[possible credential, line hidden]"
# Where the contract is written, named when a script does not answer it.
CONTRACT = "docs/instances.md"
# How many lines of a failed call are quoted, and how wide each one.
FIRST_LINES = 10
QUOTED_WIDTH = 300
# user:password@ inside a URL.
URL_PASSWORD = re.compile(r"://[^/\s:@]+:[^@\s]+@")


def number(text):
    """The type of --instance: a number from 1 to 9 (argparse shows the
    error with the usage of the command)."""
    try:
        n = int(str(text).strip())
    except ValueError:
        n = -1
    if not 1 <= n <= MAXIMUM:
        raise argparse.ArgumentTypeError("takes a number from 1 to %d (without --instance, the copy's own)" % MAXIMUM)
    return n


# --- the declaration --------------------------------------------------------

class Declaration:
    def __init__(self, repo, script, url_variables, seed_input=None):
        """url_variables: the variables of the URLs of its apps, the default
        one first (a single name is taken as a list of one); empty or None if
        it has none."""
        if isinstance(url_variables, str):
            url_variables = [url_variables]
        self.repo, self.script = repo, script
        self.url_variables = tuple(url_variables or ())
        # The default app (the first one), or None.
        self.url_variable = self.url_variables[0] if self.url_variables else None
        # SEED_PSQL, SEED_OTHER or None (not declared: itm seed refuses).
        self.seed_input = seed_input


def _valid_script(script):
    if not script or "\\" in script or script.startswith(("/", "-")) or ":" in script:
        return False
    parts = script.split("/")
    return all(p and p not in (".", "..") for p in parts)


def _parse(text, where_of, own=None):
    """{repo: (Declaration, where)} of the rows of one file. own: the repo
    whose own catalog this is (its rows have no repo column)."""
    table = {}
    for line_number, cols in repocatalog.rows(text, repo=own):
        where = "%s:%d" % (where_of, line_number)
        if len(cols) not in (3, 4) or not all(cols):
            columns = "script and URL variable (- if none), and an optional third" if own else \
                "repo, script and URL variable (- if none), and an optional fourth"
            raise ItmError("%s: %s columns separated by TAB are required: %s, the seed input (psql or other)"
                           % (where, "two" if own else "three", columns))
        repo, script, url_variable = cols[:3]
        seed_input = cols[3] if len(cols) == 4 else None
        if not REPO_NAME_RE.match(repo) or repo in (".", ".."):
            raise ItmError("%s: %r is not a repo name" % (where, repo))
        if not _valid_script(script):
            raise ItmError("%s: %r is not a relative path inside the repo (forward slashes, no ..)" % (where, script))
        url_variables = [] if url_variable == "-" else [v.strip() for v in url_variable.split(",")]
        for variable in url_variables:
            if not variable.isidentifier():
                raise ItmError("%s: %r is not a variable name (- if there is none; several, separated by commas)"
                               % (where, variable))
        if len(set(url_variables)) != len(url_variables):
            raise ItmError("%s: a URL variable is repeated in %r" % (where, url_variable))
        if seed_input is not None and seed_input not in SEED_INPUTS:
            raise ItmError("%s: the seed input is psql or other, not %r" % (where, seed_input))
        if repo in table:
            raise ItmError("%s: %r is already declared above" % (where, repo))
        table[repo] = (Declaration(repo, script, url_variables, seed_input), where)
    return table


def _same(one, other):
    return (one.script, one.url_variables, one.seed_input) == (other.script, other.url_variables, other.seed_input)


def load(root):
    """{repo: Declaration} from catalog/instances.tsv and from the
    .itm/catalog/instances.tsv that each clone in repos/ carries for itself
    (repocatalog). Without either, none. A repo declared by both takes the
    repo's own declaration, and the work folder's row has to say the same.
    Fails closed (ItmError): a file that cannot be read, a row without its
    columns (three, or two in a repo's own; one more, optional), a repo that
    is not a name, a script that is not a relative path inside the repo, a
    URL variable that is not a name (in a list separated by commas: an empty
    or a repeated one too), a seed input that is not psql or other, a
    repeated repo, or a work folder row that says something else than the
    repo's own declaration."""
    text = repocatalog.read(Path(root) / DECLARATIONS, DECLARATIONS)
    table = {repo: found for repo, (found, _) in _parse(text or "", DECLARATIONS).items()}
    for repo, where_of, own_text in repocatalog.of_clones(root, DECLARATIONS):
        for name, (own, where) in _parse(own_text, where_of, own=repo).items():
            for listed in [r for r in table if r.lower() == name.lower()]:
                if not _same(table[listed], own):
                    raise ItmError("%s declares %s, and %s says something else for it: the repo's own declaration "
                                   "is the one that counts; remove the row of %s" % (where, name, DECLARATIONS,
                                                                                     DECLARATIONS))
                del table[listed]
            table[name] = own
    return table


def declared(root, repo):
    """The Declaration of the repo, or ItmError: without one, it has no
    instances."""
    found = load(root).get(repo)
    if not found:
        raise ItmError("%s has no instances: it is not declared in %s (docs/instances.md says how)."
                       % (repo, DECLARATIONS))
    return found


# --- running the script -----------------------------------------------------

def command(copy, declaration):
    """The argv that runs the script of the declaration in the copy."""
    script = Path(copy) / declaration.script
    if not script.is_file():
        raise ItmError("%s has no %s: the script declared in %s." % (Path(copy).name, declaration.script,
                                                                     DECLARATIONS))
    real, inside = script.resolve(), Path(copy).resolve()
    if inside != real and inside not in real.parents:
        raise ItmError("%s of %s points outside the repo (a link): it is not run." % (declaration.script,
                                                                                   Path(copy).name))
    if declaration.script.endswith(".sh"):
        return [find_bash(), declaration.script]
    if declaration.script.endswith(".py"):
        return [sys.executable, declaration.script]
    return [str(script)]


def find_bash():
    """The bash that runs a .sh. On Windows, the one of Git for Windows: the
    bash of System32 is WSL, another machine with other paths and another
    localhost."""
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            base = Path(git).resolve().parent.parent
            for candidate in (base / "bin" / "bash.exe", base / "usr" / "bin" / "bash.exe"):
                if candidate.is_file():
                    return str(candidate)
        raise ItmError("The bash of Git for Windows was not found (next to git): a .sh script needs it. The bash "
                       "of System32 is WSL, and it is not used.")
    bash = shutil.which("bash")
    if not bash:
        raise ItmError("bash was not found: a .sh script needs it.")
    return bash


def run(copy, declaration, n, verb, stdin=None, stdout=None, timeout=None):
    """Run `<script> --instance N <verb>` in the copy. Returns the finished
    process; with stdout given (a file), the output goes there. A call that
    takes longer than its limit (TIMEOUTS) is stopped: ItmError."""
    argv = command(copy, declaration) + ["--instance", str(n), verb]
    limit = timeout or TIMEOUTS.get(verb, 600)
    try:
        return subprocess.run(argv, cwd=str(copy), input=stdin,
                              stdin=None if stdin is not None else subprocess.DEVNULL,
                              stdout=stdout if stdout is not None else subprocess.PIPE,
                              stderr=subprocess.STDOUT if stdout is not None else subprocess.PIPE,
                              timeout=limit)
    except subprocess.TimeoutExpired:
        raise ItmError("%s --instance %d %s took more than %d s and was stopped." % (declaration.script, n, verb,
                                                                                    limit))
    except OSError as error:
        raise ItmError("%s could not run: %s." % (declaration.script, error.strerror or error))


def parse_env(text):
    """The KEY=value lines of an --env output, in order."""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.isidentifier():
            values[key] = value
    return values


def no_contract(declaration, n, verb, name, code):
    """The first sentence when the script exits with something other than 0:
    the script of this copy did not answer the contract. A copy branched
    before its repo adopted the contract prints its own usage text, and
    without this sentence nothing says why."""
    return ("%s --instance %d %s failed in %s (exit %d): the script of this copy did not answer the instance "
            "contract (%s)." % (declaration.script, n, verb, name, code, CONTRACT))


def quote(lines):
    """Lines of the script's output, indented and cut, to go in a message."""
    return "\n".join("  " + line[:QUOTED_WIDTH] for line in lines)


def shown_lines(text, values=()):
    """The lines of an output fit to show (redact), without the empty ones."""
    return [line for line in redact(text, values).split("\n") if line.strip()]


def env(copy, name, declaration, n):
    """The variables of instance n, from --env. An error quotes the first
    lines of what the script printed, redacted, and never a KEY=value line of
    its output: those are the values."""
    proc = run(copy, declaration, n, "--env")
    if proc.returncode != 0:
        out = proc.stdout.decode("utf-8", "replace")
        values = parse_env(out).values()
        printed = proc.stderr.decode("utf-8", "replace") + "\n" + "\n".join(
            line for line in out.splitlines() if not parse_env(line))
        lines = shown_lines(printed, values)
        raise ItmError(no_contract(declaration, n, "--env", name, proc.returncode)
                       + (" Its first lines:\n" + quote(lines[:FIRST_LINES]) if lines else " It printed nothing."))
    values = parse_env(proc.stdout.decode("utf-8", "replace"))
    if not values:
        raise ItmError("%s --instance %d --env in %s printed no KEY=value line." % (declaration.script, n, name))
    return values


def _secrets(values):
    """The values to hide: each one long enough, and the password of a URL
    among them, also as it is written in the URL (percent-encoded)."""
    found = set()
    for value in values:
        if len(value) >= MIN_HIDDEN:
            found.add(value)
        try:
            password = urlsplit(value).password if "://" in value else None
        except ValueError:
            password = None
        if password:
            found.update({password, unquote(password)})
    return found


def hide(text, values, always=()):
    """The text without the values of an instance: the long ones, and the
    password of a URL even if it shows alone. `always`: values hidden
    whatever their length (those of a sensitive name: testenv.py)."""
    for value in sorted(_secrets(values) | {v for v in always if v}, key=len, reverse=True):
        text = text.replace(value, "<hidden>")
    return text


def redact(text, values=(), always=()):
    """What a script printed, fit to show: without the values of the instance
    (hide), and with every line that looks like a credential hidden (as in
    itm ci --log), including a URL with a password and a PEM block."""
    from .commands.ci import CREDENTIAL, PEM_BEGIN, PEM_END, SENSITIVE_ASSIGNMENT
    lines, in_pem = [], False
    for line in hide(text, values, always).replace("\r", "").split("\n"):
        starts = bool(PEM_BEGIN.search(line))
        secret = (in_pem or starts or bool(CREDENTIAL.search(line)) or bool(SENSITIVE_ASSIGNMENT.search(line))
                  or bool(URL_PASSWORD.search(line)))
        in_pem = (in_pem or starts) and not PEM_END.search(line)
        lines.append(HIDDEN_LINE if secret else line)
    return "\n".join(lines)


# --- reservations -----------------------------------------------------------

def folder(root):
    return Path(root) / STATE_DIR / "instances"


def _read(path):
    """(copy, state) of a reservation file, or (None, None) if it does not
    make sense: it reserves nothing then."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None, None
    fields = dict(line.split(" ", 1) for line in lines if " " in line)
    copy, state = fields.get("copy", "").strip(), fields.get("state", "").strip()
    if not WORKTREE_NAME_RE.match(copy) or state not in (RESERVED, PREPARED):
        return None, None
    return copy, state


def reservations(root, repo=None):
    """[(repo, n, copy, state, path)] of the reservations, sorted. A file that
    does not make sense comes with copy and state None."""
    result = []
    place = folder(root)
    if not place.is_dir():
        return result
    for path in sorted(place.iterdir()):
        name, _, n = path.name.rpartition("-")
        if not path.is_file() or not n.isdigit() or not 1 <= int(n) <= MAXIMUM or not REPO_NAME_RE.match(name):
            continue
        if repo is not None and name != repo:
            continue
        copy, state = _read(path)
        if copy is not None and WORKTREE_NAME_RE.match(copy).group("repo") != name:
            copy, state = None, None
        result.append((name, int(n), copy, state, path))
    return result


def _write(root, repo, n, copy, state):
    path = folder(root) / ("%s-%d" % (repo, n))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    tmp.write_text("copy %s\nstate %s\nsince %s\n" % (copy, state, time.strftime("%Y-%m-%d %H:%M:%S")),
                   encoding="utf-8")
    # On Windows, replacing a file another process is reading fails for a
    # moment: a few tries before giving up.
    for attempt in range(20):
        try:
            os.replace(str(tmp), str(path))
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
        except OSError:
            break
    try:
        tmp.unlink()
    except OSError:
        pass
    raise ItmError("The reservation %s could not be written." % path)


def alive(root, copy):
    """True if the worktree of the copy (<repo>@<issue>) exists."""
    m = WORKTREE_NAME_RE.match(copy or "")
    return bool(m) and worktree_dir(root, m.group("repo"), m.group("n")).is_dir()


def of_copy(root, copy):
    """(n, state) of the copy's reservation, or (0, None)."""
    m = WORKTREE_NAME_RE.match(copy or "")
    if not m:
        return 0, None
    for _, n, holder, state, _ in reservations(root, m.group("repo")):
        if holder == copy:
            return n, state
    return 0, None


def reserve(root, repo, copy, wait=RESERVE_WAIT):
    """(n, state) of the copy: the one it already has or, if none, the lowest
    free number, written as reserved. Under the lock instance-<repo>. A
    reservation whose worktree no longer exists frees its number."""
    with locks.take(root, repo, "instance", what="another itm instance", wait=wait):
        taken = {}
        for _, n, holder, state, path in reservations(root, repo):
            if holder == copy:
                return n, state
            if holder is None or not alive(root, holder):
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            taken[n] = holder
        free = [n for n in range(1, MAXIMUM + 1) if n not in taken]
        if not free:
            raise ItmError("The %d instances of %s are taken (%s): remove one that is no longer used "
                           "(itm instance <repo>@<n> --remove)."
                           % (MAXIMUM, repo, ", ".join("%d: %s" % (n, taken[n]) for n in sorted(taken))))
        _write(root, repo, free[0], copy, RESERVED)
        return free[0], RESERVED


def mark_prepared(root, repo, n, copy):
    """Mark the copy's reservation of n prepared, only if it is still there:
    one released meanwhile (itm instance --remove) is not brought back."""
    with locks.take(root, repo, "instance", what="another itm instance", wait=RESERVE_WAIT):
        if of_copy(root, copy) != (n, RESERVED) and of_copy(root, copy) != (n, PREPARED):
            raise ItmError("The reservation of instance %d for %s is gone while it was being prepared: "
                           "itm instance %s again." % (n, copy, copy))
        _write(root, repo, n, copy, PREPARED)


def release(root, copy):
    """Delete the reservations of the copy."""
    m = WORKTREE_NAME_RE.match(copy or "")
    if not m:
        return
    for _, _, holder, _, path in reservations(root, m.group("repo")):
        if holder == copy:
            try:
                path.unlink()
            except OSError:
                pass


def choose(root, copy, requested=None):
    """The instance a command uses in the copy, of a declared repo: 0, the
    default one, for the clone; the copy's own for a worktree, which must
    have one (it never falls back to the default environment).

    The copy's own prepared instance is used without asking. Asking for
    another one is refused: what is in that copy belongs to its own. Asking
    for one the copy has not prepared is refused too: its tests need it
    created and migrated, and --env creates nothing."""
    own, state = of_copy(root, copy)
    if requested is None and WORKTREE_NAME_RE.match(copy or "") and not own:
        raise ItmError("%s has no instance: a worktree does not use the default environment, which is the "
                       "clone's and every other session's. itm instance %s prepares its own." % (copy, copy))
    if requested is None:
        if own and state != PREPARED:
            raise ItmError("Instance %d of %s is reserved but not prepared: itm instance %s prepares it."
                           % (own, copy, copy))
        return own
    if own and own != requested:
        raise ItmError("%s has instance %d, not %d: what is in that copy belongs to %d." % (copy, own, requested, own))
    if not WORKTREE_NAME_RE.match(copy or ""):
        raise ItmError("%s is a clone: it uses the default environment. An instance goes with a worktree "
                       "(<repo>@<n>)." % copy)
    if not own or state != PREPARED:
        raise ItmError("Instance %d is not prepared in %s: itm instance %s prepares the copy's own."
                       % (requested, copy, copy))
    return requested
