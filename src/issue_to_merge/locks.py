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
  instance while a reservation of an instance of the local environment of a
          repo is chosen and written (instances.py).

Another kind works the same way; its description is generic.

A second taker is refused at once or, with `wait` seconds and a live process
holding the lock, waits up to that limit, looking every WAIT_STEP seconds and
saying once who holds it. If the process that took it no longer exists (or
the lock does not say which one it is), there is no waiting: nobody will
release it. A lock that does not say its whole process yet (empty, half
written, or unreadable while another process deletes it, as Windows does) is
looked at again for FRESH seconds, counted by the one who waits, before it is
taken as abandoned: its creator may not have written it yet, or may be
releasing it. So an abandoned one is refused after that grace, also without
`wait`.

Locks are released at the end, also on an error or Ctrl+C; on Windows a
lock that another process has open cannot be deleted, so the release tries
again for RELEASE seconds and says so if it stays behind. A lock says the
process that took it: if that process died without releasing it, stale()
lists it and the refusal message says which file to delete. Nothing deletes a
lock on its own.
"""
import argparse
import contextlib
import os
import re
import time
from pathlib import Path

from .base import ItmError, info, warn
from .config import STATE_DIR

DESCRIPTIONS = {
    "mutate": "a mutation run is changing %s",
    "suite": "the test suite of %s is running",
    "instance": "an instance of %s is being reserved",
    "instance-prepare": "the instance of %s is being prepared or removed",
    "wholesuite": "a whole suite of %s that runs one at a time is running",
    "environment": "itm verify is using the local environment of %s",
}
PROCESS = re.compile(r"^process (\d+)")
# The whole text of a lock, written at once by take(): "process <pid>, since
# <time>". Without ", since" the pid may be cut in half.
COMPLETE = re.compile(r"^process (\d+), since ")
NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")
KIND_RE = re.compile(r"^[a-z][a-z-]*$")
# Seconds between one look and the next while waiting for a lock.
WAIT_STEP = 5
# The limit of a wait without a number: half an hour.
DEFAULT_WAIT = 1800
# What the creator of a lock may take to write its process into it, and what
# one who waits looks again at a lock that does not say it yet.
FRESH = 2
# Seconds between looks at a lock that does not say its process yet.
FRESH_STEP = 0.05
# What a release keeps trying to delete a lock that another process has open
# (on Windows, one who waits reading it), and the seconds between attempts.
RELEASE = 5
RELEASE_STEP = 0.05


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


def held(root, name, kind="mutate", where=None):
    """The text of the lock, or None if it is free. A lock that exists but
    cannot be read counts as held: it fails closed."""
    lock = path(root, name, kind, where)
    try:
        return lock.read_text(encoding="utf-8").strip() or "no data"
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        return "unreadable: %s" % type(error).__name__


def message(root, name, what, kind="mutate", reason=None, where=None):
    text = held(root, name, kind, where)
    m = PROCESS.match(text or "")
    if m and process_alive(int(m.group(1))):
        advice = "If there is no other run (the process died without releasing it), delete %s."
    else:
        advice = "The process that took it no longer exists (or the lock does not say which): if no other run is " \
                 "going on, delete %s."
    return ("%s (%s): %s does not run meanwhile%s. " + advice) % (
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


def _fresh(lock):
    """True if the lock was created less than FRESH seconds ago: taking it
    creates it empty and only then writes the process. Empty and old, it is
    from a process that died in between."""
    try:
        return 0 <= time.time() - lock.stat().st_mtime < FRESH  # a future mtime says nothing
    except OSError:
        return False


def _create(root, lock, name, kind, what, reason, wait, where=None):
    """The descriptor of the newly created lock. Held by another: refused at
    once or, with `wait` seconds and a live process, waits up to the limit."""
    what = what or ("another " + kind + " run")
    limit = time.monotonic() + wait
    told = False
    incomplete_since = None
    while True:
        try:
            return os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pass
        except PermissionError as error:
            # On Windows, a lock that is a folder, or a file being deleted,
            # answers this instead of FileExistsError. With nothing there,
            # it is the folder that cannot be written.
            if not os.path.lexists(str(lock)):
                raise ItmError("The lock %s could not be created: %s." % (lock, error.strerror or error))
        except OSError as error:
            raise ItmError("The lock %s could not be created: %s." % (lock, error.strerror or error))
        text = held(root, name, kind, where)
        if text is None:
            incomplete_since = None  # released: the next one gets its own grace
            time.sleep(0.01)
            continue  # released between the attempt and the read
        if not COMPLETE.match(text):
            # Empty, half written or unreadable: just created by another that
            # has not written its process yet, or being released (on Windows a
            # file being deleted cannot be read nor stat'ed). The grace is
            # counted here, not by the mtime: a failed stat says nothing.
            now = time.monotonic()
            if incomplete_since is None:
                incomplete_since = now
            if now - incomplete_since < FRESH or _fresh(lock):
                time.sleep(FRESH_STEP)
                continue
        else:
            incomplete_since = None
        m = COMPLETE.match(text)
        # Asked once: a second answer could come after the holder released it
        # and ended, with no reading in between.
        alive = bool(m) and process_alive(int(m.group(1)))
        if (not wait or not alive) and held(root, name, kind, where) != text:
            # Released (or taken again) between the read and now: its holder
            # deletes it before it ends, so a dead process with the same text
            # still there is a lock really left behind.
            incomplete_since = None
            continue
        if not wait or text.startswith("unreadable"):
            raise ItmError(message(root, name, what, kind, reason, where))
        if not alive:
            raise ItmError("Not waiting: the process that took it no longer exists, and it will not release it. "
                           + message(root, name, what, kind, reason, where))
        left = limit - time.monotonic()
        if left <= 0:
            raise ItmError("Waited %d s and it is still held. %s" % (wait, message(root, name, what, kind, reason, where)))
        if not told:
            info("waiting: %s (%s); %s runs when it is released, with a limit of %d s"
                 % (describe(name, kind), text, what, wait))
            told = True
        time.sleep(min(WAIT_STEP, left))


@contextlib.contextmanager
def take(root, name, kind="mutate", what=None, reason=None, wait=0, where=None):
    """Hold the lock while the block runs; refuse (ItmError) if another holds
    it, or wait up to `wait` seconds for a live holder. `where`: the folder of
    the lock when the repo is outside any work folder."""
    lock = path(root, name, kind, where)
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = _create(root, lock, name, kind, what, reason, wait, where)
    mine = "process %d, since %s" % (os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(mine)
        yield
    finally:
        _release(lock, mine)


def _release(lock, mine):
    """Delete the lock if it is still ours: if someone deleted it and another
    process took it meanwhile, that one is not released from here. On Windows
    a file another process has open (one who waits, reading it) cannot be
    deleted: the delete is tried again for RELEASE seconds, and a lock left
    behind is said, not swallowed."""
    limit = time.monotonic() + RELEASE
    while True:
        try:
            if lock.read_text(encoding="utf-8").strip() not in (mine, ""):
                return
            lock.unlink()
            return
        except FileNotFoundError:
            return
        except ValueError:
            return  # not text we wrote: not ours
        except PermissionError as error:
            # The sharing violation of Windows: someone has it open now.
            if time.monotonic() < limit:
                time.sleep(RELEASE_STEP)
                continue
            failure = error
        except OSError as error:
            failure = error
        warn("the lock %s could not be released (%s) and stays behind: if no other run is going on, delete it."
             % (lock, failure.strerror or failure))
        return


def process_alive(pid):
    """True if the process exists. On Windows, os.kill with signal 0 would end
    it: OpenProcess is asked instead."""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        if not 0 < pid < 2 ** 32:
            return False
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return kernel.GetLastError() == 5  # no right to look at it, but it exists
        code = ctypes.c_ulong()
        read = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(read) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


def stale(root):
    """(file, text) of the locks whose process no longer exists, or that do
    not say which one it is. It only looks: it deletes none."""
    where = folder(root)
    if not where.is_dir():
        return []
    result = []
    for lock in sorted(where.glob("*.lock")):
        try:
            text = lock.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        m = PROCESS.match(text)
        if not m or not process_alive(int(m.group(1))):
            if not text and _fresh(lock):
                continue  # being taken right now
            result.append((lock, text or "no data"))
    return result
