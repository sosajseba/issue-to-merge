"""Choose, reserve and prepare the instance of the local environment of a
worktree per issue, in a repo declared in catalog/instances.tsv.

  itm instance <repo>@<n> [--no-prepare]
  itm instance <repo>@<n> --remove
  itm instance --list

The number is chosen and reserved in one step, under the lock
instance-<repo>: it looks at the reservations of .itm/instances/, takes the
lowest free one (1 to 9) and writes the reservation before releasing the
lock. Two sessions that reserve at once never get the same number.

Then it runs, in the worktree, `<script> --instance N --remove` (whatever an
earlier copy with that number left) and `<script> --instance N --prepare`,
and marks the reservation prepared. On screen, one line; the whole output
goes to .itm/outputs/. If preparing fails, the reservation stays and the next
itm instance prepares the same number. With --no-prepare it only reserves.

If the worktree already has its instance prepared, it says so and does
nothing. The clone keeps the default environment: instances go with
worktrees.

--remove runs `<script> --instance N --remove` in the worktree and drops its
reservation: for a pull request that is closed without a merge. A merged
worktree does not need it: the cleanup that removes it removes its instance
first.

From then on, itm seed (and the commands that run tests) use the copy's
instance by themselves. The contract a repo meets: docs/instances.md.
"""
import os
import time
from pathlib import Path

from .. import config, instances, locks
from ..base import ItmError, info
from ..repos import WORKTREE_NAME_RE, resolve_repo

KEPT_OUTPUTS = 20
# The kind of the lock held while a copy's instance is prepared or removed.
PREPARING = instances.PREPARING_LOCK


def configure(parser):
    parser.add_argument("repo", nargs="?", help="<repo>@<n>: the worktree per issue")
    parser.add_argument("--no-prepare", action="store_true", help="only choose and reserve the number")
    parser.add_argument("--remove", action="store_true", help="remove the worktree's instance and its reservation")
    parser.add_argument("--list", action="store_true", help="list the reservations of the work folder")


def new_output(root, name):
    """A new file in .itm/outputs/ for the output of the script, keeping the
    last KEPT_OUTPUTS of instance runs."""
    place = Path(root) / config.STATE_DIR / "outputs"
    place.mkdir(parents=True, exist_ok=True)
    old = sorted((p for p in place.glob("instance-*.log")), key=lambda p: p.stat().st_mtime)
    for path in old[:max(0, len(old) - KEPT_OUTPUTS + 1)]:
        try:
            path.unlink()
        except OSError:
            pass
    base = "instance-%s-%s" % (name.replace("@", "-"), time.strftime("%Y%m%d-%H%M%S"))
    path, n = place / (base + ".log"), 2
    while True:
        try:
            return path, os.fdopen(os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY), "wb")
        except FileExistsError:
            path, n = place / ("%s-%d.log" % (base, n)), n + 1


def _quoted(path, start, last=15):
    """What the failed call printed, from `start` in the output file: its
    first lines and, if there are more, its last ones, fit to show (what
    looks like a credential is hidden; the file keeps it whole, on this
    machine only)."""
    with open(str(path), "rb") as handle:
        handle.seek(start)
        text = handle.read().decode("utf-8", "replace")
    lines = instances.shown_lines(text)
    if not lines:
        return " It printed nothing."
    first = lines[:instances.FIRST_LINES]
    rest = lines[max(len(first), len(lines) - last):]
    return (" Its first lines:\n" + instances.quote(first)
            + ("\n  ..." if len(first) + len(rest) < len(lines) else "")
            + ("\nThe end:\n" + instances.quote(rest) if rest else ""))


def run_logged(root, copy, name, declaration, n, verbs):
    """Run each verb in order, all into one output file; stop at the first
    that fails (ItmError with its last lines)."""
    path, handle = new_output(root, name)
    with handle:
        for verb in verbs:
            handle.write(("$ %s --instance %d %s\n" % (declaration.script, n, verb)).encode("utf-8"))
            handle.flush()
            start = handle.tell()
            try:
                proc = instances.run(copy, declaration, n, verb, stdout=handle)
            except ItmError as error:
                handle.close()
                raise ItmError("%s The output so far: %s" % (error, path))
            if proc.returncode != 0:
                handle.close()
                raise ItmError("%s%s\nThe whole output: %s"
                               % (instances.no_contract(declaration, n, verb, name, proc.returncode),
                                  _quoted(path, start), path))
    return path


def _list(root):
    rows = instances.reservations(root)
    if not rows:
        info("no instances reserved")
        return 0
    for repo, n, copy, state, path in rows:
        if copy is None:
            info("%s %d: %s does not make sense; it reserves nothing" % (repo, n, path))
        else:
            info("%s %d: %s, %s%s" % (repo, n, copy, state, "" if instances.alive(root, copy) else
                                      " (its worktree is gone: the next reservation takes the number back)"))
    return 0


def execute(args):
    root = config.require_root()
    if args.list:
        if args.repo or args.remove or args.no_prepare:
            raise ItmError("--list goes alone.")
        return _list(root)
    if not args.repo:
        raise ItmError("Missing <repo>@<n>: the worktree per issue.")
    m = WORKTREE_NAME_RE.match(args.repo)
    if not m:
        raise ItmError("itm instance goes with a worktree per issue (<repo>@<n>): the clone keeps the default "
                       "environment.")
    if args.remove and args.no_prepare:
        raise ItmError("--remove and --no-prepare do not go together.")
    copy = resolve_repo(root, args.repo)
    repo, name = m.group("repo"), args.repo
    declaration = instances.declared(root, repo)
    # One itm instance at a time per copy: two that prepare (or one that
    # prepares and one that removes) the same number would step on each other.
    with locks.take(root, name, PREPARING, what="another itm instance on %s" % name):
        if args.remove:
            return _remove(root, copy, name, declaration)
        return _reserve_and_prepare(root, copy, repo, name, declaration, args.no_prepare)


def _reserve_and_prepare(root, copy, repo, name, declaration, no_prepare):
    n, state = instances.reserve(root, repo, name)
    if state == instances.PREPARED:
        info("%s already has instance %d, prepared: nothing to do. If its migrations changed, itm instance %s "
             "--remove and again." % (name, n, name))
        return 0
    info("instance %d reserved for %s" % (n, name))
    if no_prepare:
        info("not prepared: itm instance %s prepares it" % name)
        return 0
    info("preparing instance %d (%s --instance %d --prepare)..." % (n, declaration.script, n))
    path = run_logged(root, copy, name, declaration, n, ["--remove", "--prepare"])
    instances.mark_prepared(root, repo, n, name)
    info("instance %d ready in %s; itm seed uses it by itself. Output: %s" % (n, name, path))
    return 0


def _remove(root, copy, name, declaration):
    n, _ = instances.of_copy(root, name)
    if not n:
        info("%s has no instance reserved: nothing to remove." % name)
        return 0
    path = run_logged(root, copy, name, declaration, n, ["--remove"])
    instances.release(root, name)
    info("instance %d of %s removed, and its reservation. Output: %s" % (n, name, path))
    return 0
