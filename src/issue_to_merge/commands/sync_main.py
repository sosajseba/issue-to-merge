"""Bring the current default branch of the remote into the work branch: the
"git pull origin main" before opening or updating a pull request whose main
moved.

  itm sync-main <repo> [--with-changes]

It fetches and merges origin/<default branch> into the current branch. If
there are conflicts it stops and lists them: they are resolved in the files,
staged with git add and closed with git commit --no-edit. The message it
leaves ready is git's without the list of conflicting files git adds to it
("# Conflicts:"), which with --no-edit would stay in the commit, where the
push control could refuse it for the name of a file. In that commit the hooks
check only the resolution, not what main brings.

With uncommitted changes it stops, unless --with-changes: it keeps what is
pending (new files too) with git stash push -u, merges and applies it again.
If the merge has conflicts, the pending work stays stashed until the merge
is closed; if applying it again collides with what main brought, it leaves
the conflicts in view, lists them and does not drop what was stashed.

Before merging it warns if a file the branch adds and one main adds carry
the same number at the start of the name, in the same folder (two
migrations 0124_...): git does not see a conflict, and the branch's one has
to be renumbered.
"""
import os
import posixpath
import re
import sys

from .. import config, session
from .. import gitutil as git
from ..base import ItmError, info, warn
from ..repos import (default_branch, display_name, ensure_repo_config, require_work_branch, resolve_repo)

STASH_MESSAGE = "itm sync-main: uncommitted changes of %s"
NUMBERED = re.compile(r"^(\d+)[-_.]")


def configure(parser):
    parser.add_argument("repo")
    parser.add_argument("--with-changes", action="store_true",
                        help="stash what is not committed, bring main and apply it again")


def _conflicts(repo):
    return (git.out(["-C", repo, "diff", "--name-only", "--diff-filter=U"]) or "").splitlines()


def clean_message(text):
    """The merge message without the comment lines git adds (the list of
    conflicts and its instructions), with a single final line break."""
    lines = [l.rstrip() for l in (text or "").splitlines() if not l.lstrip().startswith("#")]
    return "\n".join(lines).strip() + "\n"


def _clean_merge_message(repo, main, branch):
    """Rewrite the MERGE_MSG git leaves, without the list of conflicts. True
    if it was cleaned."""
    path = git.out(["-C", repo, "rev-parse", "--git-path", "MERGE_MSG"])
    if not path:
        return False
    path = os.path.join(str(repo), path)
    try:
        with open(path, encoding="utf-8") as handle:
            cleaned = clean_message(handle.read())
        if not cleaned.strip():
            cleaned = "Merge remote-tracking branch 'origin/%s' into %s\n" % (main, branch)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(cleaned)
    except (OSError, UnicodeError):
        return False
    return True


def repeated_numbers(repo, main_ref):
    """The pairs (the branch's, main's) of files new on both sides with the
    same number at the start of the name and in the same folder."""
    base = git.out(["-C", repo, "merge-base", "HEAD", main_ref])
    if not base:
        return []

    def new_files(until):
        listing = git.out(["-C", repo, "diff", "--name-only", "--no-renames", "--diff-filter=A", base, until]) or ""
        by_number = {}
        for path in listing.splitlines():
            m = NUMBERED.match(posixpath.basename(path))
            if m:
                by_number.setdefault((posixpath.dirname(path), int(m.group(1))), []).append(path)
        return by_number

    from_main = new_files(main_ref)
    pairs = []
    for key, paths in sorted(new_files("HEAD").items()):
        for own in paths:
            pairs.extend((own, other) for other in from_main.get(key, []) if other != own)
    return pairs


def _print_conflicts(paths):
    print("\nConflicts to resolve:", file=sys.stderr)
    for path in paths:
        print("  " + path, file=sys.stderr)


def execute(args):
    session.require_repo(args.repo, "itm sync-main")
    root = config.require_root()
    cfg = config.load(root)
    repo = resolve_repo(root, args.repo)
    ensure_repo_config(root, repo, cfg)
    branch = require_work_branch(repo)
    name = display_name(root, repo)
    status = git.out(["-C", repo, "status", "--porcelain"])
    if status is None:
        raise ItmError("The state of %s could not be read." % name)
    dirty = bool(status)
    if dirty and not args.with_changes:
        raise ItmError("%s has uncommitted changes. Commit them, or use itm sync-main %s --with-changes to stash "
                       "them, bring main and apply them again." % (name, name))

    if git.passthrough(git.net_args(cfg) + ["-C", repo, "fetch", "--quiet", "origin"], env=git.quiet_env()) != 0:
        raise ItmError("origin could not be fetched.")
    main = default_branch(repo)
    if not main:
        raise ItmError("The repo has no default branch on origin.")

    if git.ok(["-C", repo, "merge-base", "--is-ancestor", "refs/remotes/origin/" + main, "HEAD"]):
        info("%s already contains the current %s." % (branch, main))
        return 0

    for own, other in repeated_numbers(repo, "refs/remotes/origin/" + main):
        warn("%s (of the branch) and %s (of %s) carry the same number: renumber the branch's one, in its name and "
             "wherever it is cited." % (own, other, main))

    stash = None
    if dirty:
        message = STASH_MESSAGE % branch
        before = git.out(["-C", repo, "rev-parse", "--verify", "--quiet", "refs/stash"])
        git.must(["-C", repo, "stash", "push", "--include-untracked", "--quiet", "-m", message],
                 message="The uncommitted changes could not be stashed (git stash).")
        # The stash list is shared by every worktree of the repo: what is
        # applied again is this commit, never "the top of the stack". If the
        # top did not change, nothing was stashed, and the top is someone
        # else's.
        stash = git.out(["-C", repo, "rev-parse", "--verify", "--quiet", "refs/stash"])
        if not stash or stash == before:
            raise ItmError("git stash saved nothing of %s, although its state is not clean (a submodule?): nothing "
                           "was merged. Commit or clean it by hand." % name)
        info("Uncommitted changes stashed (git stash, \"%s\", %s)." % (message, stash[:10]))

    behind = git.out(["-C", repo, "rev-list", "--count", "HEAD..refs/remotes/origin/" + main])
    info("Merging origin/%s into %s (%s new commit(s))..." % (main, branch, behind))
    if git.passthrough(["-C", repo, "merge", "--no-edit", "origin/" + main]) != 0:
        conflicts = _conflicts(repo)
        if conflicts:
            _print_conflicts(conflicts)
            if _clean_merge_message(repo, main, branch):
                print("\nResolve them, stage them with git -C <repo> add <file> and close the merge with git -C "
                      "<repo> commit --no-edit: the message no longer has the list of conflicts.", file=sys.stderr)
            else:
                print("\nResolve them, stage them with git add <file> and close the merge with git commit -m "
                      "\"Merge remote-tracking branch 'origin/%s' into %s\" (the message git leaves could not be "
                      "cleaned: with --no-edit it would carry the list of conflicts)." % (main, branch),
                      file=sys.stderr)
            print("To drop it: git merge --abort (in %s)" % name, file=sys.stderr)
        if stash:
            print("What was not committed is still stashed (%s): after the merge (or the abort), git stash apply %s "
                  "and then drop that entry." % (stash[:10], stash), file=sys.stderr)
        return 1
    info("%s brought up to date with %s." % (branch, main))

    if stash:
        if git.passthrough(["-C", repo, "stash", "apply", "--quiet", stash]) == 0:
            _drop(repo, stash)
            info("Uncommitted changes applied again.")
            return 0
        conflicts = _conflicts(repo)
        if conflicts:
            _print_conflicts(conflicts)
        print("\nWhat was not committed collided with what %s brought, and it is still stashed (%s, not dropped). "
              "Resolve the conflicts in the files, unstage them with git reset -q and then drop that stash entry."
              % (main, stash), file=sys.stderr)
        return 1
    return 0


def _drop(repo, stash):
    """Drop the stash entry that is this commit, wherever it is in the list
    now (another worktree may have stashed meanwhile)."""
    listing = git.out(["-C", repo, "stash", "list", "--format=%H %gd"]) or ""
    for line in listing.splitlines():
        sha, _, ref = line.partition(" ")
        if sha == stash:
            git.run(["-C", repo, "stash", "drop", "--quiet", ref])
            return
