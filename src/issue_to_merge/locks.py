"""Locks between sessions: while a run does not admit another one at the same
time on the same repo.

Each lock is a file in .itm/locks/ of the work folder, named
<kind>-<name>.lock, where name is a repo or a worktree (<repo>@<n>). The kinds
in use:

  mutate  while a mutation run changes a file of a repo or a worktree: a
          second mutation run, or a commit, on it is refused.
  suite   while the tests of a repo run: two runs at once step on each
          other's data. It goes by the repo (or by its instance,
          <repo>@instance<N>: testenv.py), not by the worktree.
  wholesuite while a whole suite listed in catalog/serial-suites.tsv runs.
  journal while a commit or a push of the journal runs (journal.py): a
          second one waits for it.
  instance while a reservation of an instance of the local environment of a
          repo is chosen and written (instances.py).

Another kind works the same way; its description is generic.

Holding a lock is holding the lock of the system on its file (flock on Linux
and macOS, a byte-range lock on Windows), not the file existing: the file is
created once and never deleted. So the system releases it when its process
ends, however it ends, and nobody has to guess whether a holder is dead or
delete a lock left behind. Deleting files that others are reading is what
raced on Windows (#27, #30, #33, #60): nothing is deleted any more.

The file says who holds it ("process <pid>, since <time>"), only for the
messages. On Windows a byte-range lock keeps others from reading the bytes it
covers, so the lock goes on a byte far after that text.

A second taker is refused at once or, with `wait` seconds, waits up to that
limit, looking every WAIT_STEP seconds and saying once who holds it. Before
refusing, it looks again for PROBE seconds, and so does held() before saying
it is held: held() takes the lock for an instant to see whether it is free.
"""
import argparse
import contextlib
import errno
import os
import re
import time
from pathlib import Path

from .base import ItmError, info
from .config import STATE_DIR

if os.name == "nt":
    import msvcrt
else:
    import fcntl

DESCRIPTIONS = {
    "mutate": "a mutation run is changing %s",
    "suite": "the test suite of %s is running",
    "instance": "an instance of %s is being reserved",
    "instance-prepare": "the instance of %s is being prepared or removed",
    "wholesuite": "a whole suite of %s that runs one at a time is running",
    "environment": "itm verify is using the local environment of %s",
    "journal": "a commit or push of the %s is running",
}
NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")
KIND_RE = re.compile(r"^[a-z][a-z-]*$")
# Seconds between one look and the next while waiting for a lock.
WAIT_STEP = 5
# The limit of a wait without a number: half an hour.
DEFAULT_WAIT = 1800
# What a taker looks again before refusing, and the seconds between looks:
# held() holds the lock for an instant to see whether it is free.
PROBE = 0.5
PROBE_STEP = 0.02
# The bytes of the text of who holds it, written over in place: the file is
# never truncated, and on Windows the lock goes on the byte at OFFSET.
TEXT_SIZE = 256
OFFSET = 1 << 30
OPEN_FLAGS = os.O_RDWR | getattr(os, "O_BINARY", 0)


def folder(root):
    return Path(root) / STATE_DIR / "locks"


def path(root, name, kind="mutate", where=None):
    """The file of a lock: in .itm/locks/ of the work folder `root` or, for a
    repo outside any work folder, in the folder `where`."""
    if not NAME_RE.match(name or "") or name in (".", "..") or not KIND_RE.match(kind or ""):
        raise ItmError("%r / %r is not a lock name and kind." % (name, kind))
    return (Path(where) if where is not None else folder(root)) / ("%s-%s.lock" % (kind, name))


def describe(name, kind):
    return DESCRIPTIONS.get(kind, "a " + kind + " lock of %s is held") % name


def _try(fd):
    """Take the lock of the system on the open file: False if another holds
    it."""
    if os.name == "nt":
        os.lseek(fd, OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EDEADLOCK):
                return False
            raise
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _untake(fd):
    if os.name == "nt":
        os.lseek(fd, OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _probe(fd):
    """_try, looking again for PROBE seconds before saying it is held: another
    held() may be holding it for an instant to see whether it is free."""
    limit = time.monotonic() + PROBE
    while not _try(fd):
        if time.monotonic() >= limit:
            return False
        time.sleep(PROBE_STEP)
    return True


def _write(fd, text):
    data = text.encode("utf-8")[:TEXT_SIZE]
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, data + b" " * (TEXT_SIZE - len(data)))


def _text(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    return os.read(fd, TEXT_SIZE).decode("utf-8", "replace").strip()


def _held_file(lock):
    """The text of who holds the lock, or None if it is free. A lock that
    cannot be opened counts as held: it fails closed."""
    try:
        fd = os.open(str(lock), OPEN_FLAGS)
    except FileNotFoundError:
        return None
    except OSError as error:
        return "unreadable: %s" % type(error).__name__
    try:
        if _probe(fd):
            _untake(fd)
            return None
        return _text(fd) or "no data"
    except OSError as error:
        return "unreadable: %s" % type(error).__name__
    finally:
        os.close(fd)


def held(root, name, kind="mutate", where=None):
    """The text of who holds the lock, or None if it is free."""
    return _held_file(path(root, name, kind, where))


def message(root, name, what, kind="mutate", reason=None, where=None):
    text = held(root, name, kind, where) or "just released"
    return "%s (%s): %s does not run meanwhile%s. It is released when that run ends (the lock is %s)." % (
        describe(name, kind), text, what, (", because " + reason) if reason else "", path(root, name, kind, where))


def wait_seconds(text):
    """The limit of --wait: a whole number of seconds above zero."""
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value <= 0:
        raise argparse.ArgumentTypeError("--wait takes the seconds of the limit, a whole number above zero: %r" % text)
    return value


def _acquire(fd, root, name, kind, what, reason, wait, where):
    """Take the lock on the open file. Held by another: refused at once or,
    with `wait` seconds, waits up to the limit."""
    what = what or ("another " + kind + " run")
    limit = time.monotonic() + wait
    told = False
    while True:
        if _probe(fd):
            return
        if not wait:
            raise ItmError(message(root, name, what, kind, reason, where))
        left = limit - time.monotonic()
        if left <= 0:
            raise ItmError("Waited %d s and it is still held. %s" % (wait, message(root, name, what, kind, reason, where)))
        if not told:
            info("waiting: %s (%s); %s runs when it is released, with a limit of %d s"
                 % (describe(name, kind), _text(fd) or "no data", what, wait))
            told = True
        time.sleep(min(WAIT_STEP, left))


@contextlib.contextmanager
def take(root, name, kind="mutate", what=None, reason=None, wait=0, where=None):
    """Hold the lock while the block runs; refuse (ItmError) if another holds
    it, or wait up to `wait` seconds. `where`: the folder of the lock when the
    repo is outside any work folder."""
    lock = path(root, name, kind, where)
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock), OPEN_FLAGS | os.O_CREAT)
    except OSError as error:
        raise ItmError("The lock %s could not be opened: %s." % (lock, error.strerror or error))
    try:
        try:
            _acquire(fd, root, name, kind, what, reason, wait, where)
        except OSError as error:
            raise ItmError("The lock %s could not be taken: %s." % (lock, error.strerror or error))
        try:
            try:
                _write(fd, "process %d, since %s" % (os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S")))
            except OSError as error:
                raise ItmError("The lock %s could not be written: %s." % (lock, error.strerror or error))
            yield
        finally:
            try:
                _write(fd, "")
                _untake(fd)
            except OSError:
                pass  # closing the file releases it anyway
    finally:
        os.close(fd)


def taken(root):
    """(file, text) of the locks held right now. A file without a holder is
    a lock already released: it says nothing."""
    where = folder(root)
    if not where.is_dir():
        return []
    result = []
    for lock in sorted(where.glob("*.lock")):
        text = _held_file(lock)
        if text is not None:
            result.append((lock, text))
    return result
