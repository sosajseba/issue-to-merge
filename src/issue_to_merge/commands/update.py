"""Bring the work folder (its rules) and the journal up to date from their
remotes. It is the first step of every session and of every new request.

  itm update            asks the remote if it is time, and fast-forwards
  itm update --force    asks the remote now, even if it was asked a moment ago

The remote is asked at most once every ITM_UPDATE_MINUTES (30 by default, in
itm.env or .itm/config.env): within that interval nothing goes to the
network, so running it again costs nothing, and it says when the remote was
last asked. The exception: if the work folder is on a branch with commits
that are not on origin/<default> according to the last fetch, it asks
anyway. That branch may already be merged, and with the old data it would
look pending (and a push would create it again on GitHub).

Only fast-forward: it never merges, rebases, stashes or resets. Local changes
that collide with what arrives, a history that diverged or a remote that
cannot be reached are reported, left as they are, and the exit code is 1.

Then it cleans up the merged work branches of the work folder, locally and on
GitHub (cleanup.py): if the branch in use is one of them and has no changes,
it goes back to the default branch and deletes it. A branch that was never
pushed, one with commits that are not on the default branch, and the branch
in use with uncommitted changes are never touched. A merged branch that lives
in a worktree of the work folder (.itm/wt/<slug>, created by itm branch
work-folder --worktree) goes with its worktree, if the worktree is clean.

It does not touch the repos in repos/: that is what itm branch (at the start
of each task) and itm update-repos do. A work folder or a journal that is not
a git repository, or has no remote, is simply skipped.

Last, without network, it says which rows of the work folder's catalog
(catalog/instances.tsv, mutations.tsv, serial-suites.tsv, reserved.tsv)
repeat one that the repo now carries in its own .itm/catalog/: they can be
removed.

In an autopilot session it does nothing: the work folder and the journal are
the person's.
"""
import re
import time
from collections import OrderedDict
from pathlib import Path

from .. import config, journal, repocatalog, session
from .. import gitutil as git
from ..base import ItmError, info
from ..cleanup import clean_merged
from ..repos import default_branch

STAMP = "itm-last-fetch"
# Without network, the first step of a session has to fail fast: no
# credential prompts and no stalled connection.
NET_OPTS = ["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=20"]
WORK_FOLDER = "work folder"
JOURNAL = "journal"


def configure(parser):
    parser.add_argument("--force", action="store_true", help="ask the remote now")


def sanitize(text, remote=None):
    """Remotes are never printed: the remote itself (it may be a path) and
    any URL in a message of git are replaced."""
    if remote:
        text = text.replace(remote, "<remote>")
    text = re.sub(r"[A-Za-z][A-Za-z0-9+.-]*://[^ '\"]+", "<remote>", text)
    return re.sub(r"\b[\w.-]+@[\w.-]+:[\w./~-]+", "<remote>", text)


def summarize_paths(files):
    """Paths grouped by their first folder: "AGENTS.md, catalog/ (2)"."""
    counts = OrderedDict()
    for path in sorted(files):
        key = path.split("/", 1)[0] + "/" if "/" in path else path
        counts[key] = counts.get(key, 0) + 1
    return ", ".join("%s (%d)" % (k, n) if k.endswith("/") else k for k, n in sorted(counts.items()))


def _current(path):
    return git.out(["-C", path, "symbolic-ref", "--quiet", "--short", "HEAD"])


class Updater:
    def __init__(self, root, cfg, force):
        self.root, self.cfg, self.force = root, cfg, force
        self.attention = 0
        interval = cfg.update_minutes
        if not re.match(r"^\d+$", interval):
            raise ItmError('ITM_UPDATE_MINUTES has to be a number of minutes, not "%s".' % interval)
        self.interval = int(interval)
        self.env = git.quiet_env()

    def detail(self, text):
        info("  " + text)

    def problem(self, text):
        info("  [!!] " + text)
        self.attention += 1

    @staticmethod
    def read_refs(path, branch):
        """<branch> and origin/<branch> with one call to git."""
        refs = {"main": None, "main_short": None, "in_use": False, "origin": None, "origin_short": None}
        listing = git.out(["-C", path, "for-each-ref", "--format=%(refname) %(objectname) %(objectname:short) %(HEAD)",
                           "refs/heads/" + branch, "refs/remotes/origin/" + branch]) or ""
        for line in listing.splitlines():
            parts = line.split()
            if parts[0] == "refs/heads/" + branch:
                refs["main"], refs["main_short"] = parts[1], parts[2]
                refs["in_use"] = len(parts) > 3 and parts[3] == "*"
            else:
                refs["origin"], refs["origin_short"] = parts[1], parts[2]
        return refs

    @staticmethod
    def advance(path, branch, in_use):
        """Fast-forward <branch> to origin. If it is the branch in use, with
        merge --ff-only, which never overwrites local changes; otherwise
        without switching branches. The error, or "" if it worked."""
        if in_use:
            result = git.run(["-C", path, "merge", "--ff-only", "--quiet", "refs/remotes/origin/" + branch])
        else:
            result = git.run(["-C", path, "fetch", "--quiet", "--no-write-fetch-head", ".",
                              "refs/remotes/origin/%s:refs/heads/%s" % (branch, branch)])
        return "" if result.returncode == 0 else (result.stderr + result.stdout)

    @staticmethod
    def explain(error):
        # git lists with a tab the local files the fast-forward would overwrite.
        files = [line[1:] for line in error.splitlines() if line.startswith("\t")]
        if files:
            return "local changes that collide with what arrives: " + ", ".join(files)
        return sanitize((error.strip().splitlines() or ["unknown error"])[0])

    @staticmethod
    def own_branch(path, branch):
        """True if the folder is on a branch other than <branch> with commits
        that are not on origin/<branch> according to the last fetch."""
        current = _current(path)
        if not current or current == branch:
            return False
        own = git.out(["-C", path, "rev-list", "--count", "refs/remotes/origin/%s..HEAD" % branch])
        return own is not None and own.isdigit() and int(own) > 0

    def branch_note(self, path, branch, origin_sha):
        """The rules are read from disk: if the work folder is not on the
        default branch, what is new there is not in view."""
        current = _current(path)
        if not current:
            self.detail("the work folder has a detached HEAD (a merge or rebase halfway?): what is on disk is not %s."
                        % branch)
            return
        if not origin_sha:
            return
        own = int(git.out(["-C", path, "rev-list", "--count", "refs/remotes/origin/%s..HEAD" % branch]) or "0")
        lag = int(git.out(["-C", path, "rev-list", "--count", "HEAD..refs/remotes/origin/" + branch]) or "0")
        if own == 0 and lag == 0:
            self.detail("the work folder is on %s, equal to %s." % (current, branch))
        elif own == 0:
            # A merged branch is cleaned up on its own: if it gets here, it was
            # not pushed or it has uncommitted changes.
            self.detail("the work folder is on %s, with no commits of its own; %s has %d more commit(s)."
                        % (current, branch, lag))
        elif lag == 0:
            self.detail("the work folder is on %s, with %d commit(s) not yet on %s." % (current, own, branch))
        else:
            self.detail("the work folder is on %s, with %d commit(s) not on %s and %d of %s not on the branch."
                        % (current, own, branch, lag, branch))

    def fetch(self, path, git_dir, branch, label):
        """(when, failed, error): asks origin unless it was asked within the
        interval. The stamp of the last fetch lives in the git folder."""
        stamp_file = git_dir / STAMP
        stamp = None
        try:
            content = stamp_file.read_text(encoding="utf-8", errors="replace").strip() if stamp_file.is_file() else ""
        except OSError:
            content = ""
        if content.isdigit():
            stamp = int(content)
        now = int(time.time())
        recent = stamp is not None and stamp <= now and now - stamp < self.interval * 60
        own = label == WORK_FOLDER and self.own_branch(path, branch)
        if not self.force and recent and not own:
            return "remote asked %d min ago; --force to ask now" % ((now - stamp) // 60), False, ""
        result = git.run(git.net_args(self.cfg) + ["-C", path] + NET_OPTS + ["fetch", "--prune", "--quiet", "origin"],
                         env=self.env)
        if result.returncode != 0:
            return "the remote could not be asked", True, result.stderr
        # Written aside and renamed: another session never reads it half written.
        partial = git_dir / (STAMP + ".tmp")
        partial.write_text("%d\n" % now, encoding="utf-8")
        partial.replace(stamp_file)
        return "remote asked now", False, ""

    def update(self, path, label, branch=None):
        path = Path(path)
        if not (path / ".git").exists():
            if label == WORK_FOLDER:
                info("%s: not a git repository, nothing to bring" % label)
            return
        remotes = (git.out(["-C", path, "remote"]) or "").split()
        if "origin" not in remotes:
            # A journal without a remote stays on this machine: it is not an error.
            info("%s: no origin remote, nothing to bring" % label)
            return
        git_dir = git.out(["-C", path, "rev-parse", "--absolute-git-dir"])
        if not git_dir:
            self.problem("%s: its git folder could not be read." % label)
            return

        main = branch or default_branch(path) or "main"
        when, fetch_failed, fetch_error = self.fetch(path, Path(git_dir), main, label)
        if not branch:
            main = default_branch(path) or main
        refs = self.read_refs(path, main)

        if not refs["main"] or not refs["origin"]:
            info("%s: %s or origin/%s is missing (%s)" % (label, main, main, when))
        elif refs["main"] == refs["origin"]:
            info("%s: %s up to date at %s (%s)" % (label, main, refs["main_short"], when))
        else:
            self.compare(path, label, main, refs, when)

        if fetch_failed:
            remote = git.out(["-C", path, "remote", "get-url", "origin"])
            self.problem("the remote could not be asked; going on with what is local. "
                         + sanitize((fetch_error.strip().splitlines() or [""])[0], remote))
        if label == WORK_FOLDER:
            removed = clean_merged(self.root, path, self.cfg, main, allow_switch=True)
            if removed:
                self.detail("merged branches, deleted: " + ", ".join(removed))
            if _current(path) != main:
                self.branch_note(path, main, refs["origin"])

    def compare(self, path, label, main, refs, when):
        counts = (git.out(["-C", path, "rev-list", "--left-right", "--count",
                           "%s...%s" % (refs["main"], refs["origin"])]) or "0 0").split()
        ahead, behind = int(counts[0]), int(counts[1])
        if ahead == 0:
            error = self.advance(path, main, refs["in_use"])
            if error:
                info("%s: %s is %d commit(s) behind origin/%s (%s)" % (label, main, behind, main, when))
                self.problem("it could not be fast-forwarded: " + self.explain(error))
                return
            info("%s: %s fast-forwarded %d commit(s), %s..%s (%s)"
                 % (label, main, behind, refs["main_short"], refs["origin_short"], when))
            files = (git.out(["-C", path, "diff", "--name-only", refs["main"], refs["origin"]]) or "").splitlines()
            if files:
                self.detail("changed: " + summarize_paths(files))
            if label == WORK_FOLDER and refs["in_use"] and "AGENTS.md" in files:
                self.detail("AGENTS.md changed: read it again before going on, the copy loaded at the start of the "
                            "session is old.")
        elif behind == 0:
            info("%s: %s has %d commit(s) not pushed (%s)" % (label, main, ahead, when))
            if label == JOURNAL:
                self.detail("push them before changing machines: itm journal push --list shows which ones")
            else:
                self.problem("they are left as they are: changes to the work folder go through a branch and a pull "
                             "request.")
        else:
            info("%s: %s and origin/%s diverged, %d commit(s) of its own and %d of the remote (%s)"
                 % (label, main, main, ahead, behind, when))
            self.problem("not touched: decide it with the person.")


def execute(args):
    root = config.require_root()
    if session.current():
        info("This is an autopilot session (%s): the work folder and the journal are the person's; nothing is "
             "updated." % session.current())
        return 0
    updater = Updater(root, config.load(root), args.force)
    updater.update(root, WORK_FOLDER)
    updater.update(journal.folder(root), JOURNAL, journal.BRANCH)
    for line in repocatalog.repeated(root):
        info("catalog: %s" % line)
    if updater.attention:
        info("\n%d point(s) need attention: tell the person before solving them." % updater.attention)
        return 1
    return 0
