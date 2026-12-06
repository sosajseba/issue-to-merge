"""Create the work branch of a task in a repo of the work folder
(flows/branches.md).

  itm branch <repo> --branch feature/<slug> --task "<what is done>" [--ref <file> ...] [--offline]
  itm branch <repo> --branch fix/<n>-<slug> --task "<what is done>" --worktree

The branch (feature/*, fix/* or hotfix/*) comes from the default branch of
the remote (origin/HEAD, or main or master) and its pull request goes back to
it.

Before branching, origin is fetched and the local default branch is moved
forward (fast-forward only); if it has commits of its own, it stops.
Without --worktree the clone may belong to another session, so it also stops
on uncommitted changes, untracked files (the ones git does not ignore) and a
branch in use with commits that are not in the default branch of the remote,
and points to --worktree; a branch in use that is already merged does not
stop it. --ref adds context (the request in journal/requests/, for example).
Base, target, task and references stay in the git configuration of the
branch, for itm push. After the branch is created, the merged work branches
of the repo are cleaned up, locally and on the remote (cleanup.py).

If the name already exists on origin and GitHub reports it merged with that
same tip (it was left alive from before branches were deleted on merge), it
is deleted and the command goes on; otherwise it stops.

With --worktree the branch goes to its own worktree, repos/.wt/<repo>-<n>,
so that several sessions can work on the same repo at once without stepping
on each other. <n> is the issue number the slug of the branch starts with; it
refuses if there is already a branch or a worktree for that number. It comes
from origin/<default> just fetched and does not touch the clone: neither its
branch in use, nor its files, nor its local default branch. It shares the
configuration of the clone (identity, hooks, SSH), and the local files of the
clone that git ignores and that set up the environment (.env, .env.local,
dev.env, *.local) are copied without being shown. What is installed
(node_modules) is not copied. The other commands take it as <repo>@<n>: itm
commit demo@12, itm push demo@12 --pr ... When its branch is merged, the
cleanup removes the worktree if it is clean.
"""
import re
import shutil
from pathlib import Path

from .. import config, session
from .. import gitutil as git
from ..base import ItmError, info
from ..cleanup import clean_merged, clean_merged_remote
from ..repos import (branch_is_allowed_work, branch_is_protected, ensure_repo_config, issue_number,
                     require_clean, require_default_branch, resolve_repo, same_path, untracked_files, worktree_dir,
                     worktree_of, worktrees)

# The local files a worktree needs from the clone: the ones git ignores that
# set up the environment (dev.env, .env, .env.local, config.local).
LOCAL_FILES = re.compile(r"(^|/)(\.env(\.[^/]+)?|[^/]+\.env|[^/]+\.local)$")

ANOTHER_SESSION = ("the clone may belong to another session: it is not moved. Create the branch in its own worktree, "
                   "with itm branch %s --branch fix/<n>-<slug> --task ... --worktree")


def configure(parser):
    parser.add_argument("repo")
    parser.add_argument("--branch", required=True, help="feature/<slug>, fix/<slug> or hotfix/<slug>")
    parser.add_argument("--task", required=True, help="what is done on the branch")
    parser.add_argument("--ref", action="append", default=[], help="a reference file (can be repeated)")
    parser.add_argument("--offline", action="store_true", help="without fetch: the base may be old")
    parser.add_argument("--worktree", action="store_true",
                        help="the branch in its own worktree, repos/.wt/<repo>-<n>, without touching the clone")


def _references(root, refs):
    """The reference files, relative to the work folder when they are in it.
    One that does not exist stops everything."""
    result = []
    for ref in refs:
        path = Path(ref) if Path(ref).is_absolute() else Path(root) / ref
        if not path.is_file():
            raise ItmError("The reference file %s does not exist." % path)
        try:
            result.append(path.resolve().relative_to(Path(root).resolve()).as_posix())
        except ValueError:
            result.append(path.resolve().as_posix())
    return result


def execute(args):
    session.require_repo(args.repo, "itm branch")
    root = config.require_root()
    cfg = config.load(root)
    branch, task = args.branch, args.task
    if not task.strip():
        raise ItmError("Describe the task with --task.")
    refs = _references(root, args.ref)

    repo = resolve_repo(root, args.repo)
    if worktree_of(root, repo):
        raise ItmError("%s is a worktree: a branch is created from its repo (itm branch %s ...)."
                       % (args.repo, args.repo.split("@")[0]))
    if branch_is_protected(branch):
        raise ItmError("%s is not valid as a work branch." % branch)
    if not branch_is_allowed_work(branch):
        raise ItmError("%s does not follow the policy: use feature/*, fix/* or hotfix/* without spaces." % branch)
    if not git.ok(["-C", repo, "check-ref-format", "--branch", branch]):
        raise ItmError("%s is not a valid branch name for git." % branch)
    if git.ok(["-C", repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch]):
        raise ItmError("The branch %s already exists in %s." % (branch, repo.name))
    number = _check_worktree(root, repo, branch) if args.worktree else None
    ensure_repo_config(root, repo, cfg)
    if not args.worktree:
        require_clean(repo, allow_untracked=True)
        _clone_is_free(repo)

    if not args.offline:
        if git.passthrough(git.net_args(cfg) + ["-C", repo, "fetch", "--prune", "--quiet", "origin"],
                           env=git.quiet_env()) != 0:
            raise ItmError("origin could not be fetched. Check the network, or use --offline knowing that the base "
                           "may be old.")
    if git.ok(["-C", repo, "show-ref", "--verify", "--quiet", "refs/remotes/origin/" + branch]):
        if args.offline or not clean_merged_remote(repo, cfg, only=branch):
            raise ItmError("The branch %s already exists on origin, and GitHub does not report it merged (or it could "
                           "not be asked). Use another name." % branch)
        info("The branch %s was already merged and had been left on origin: it was deleted." % branch)

    base = require_default_branch(repo)
    if args.worktree:
        return _create_worktree(root, cfg, repo, number, branch, base, task, refs, args.offline)
    _branch_in_use_is_free(repo, base)

    # Move the local base forward to origin (fast-forward only).
    has_remote = git.ok(["-C", repo, "show-ref", "--verify", "--quiet", "refs/remotes/origin/" + base])
    has_local = git.ok(["-C", repo, "show-ref", "--verify", "--quiet", "refs/heads/" + base])
    if not args.offline and has_remote and has_local:
        if not git.ok(["-C", repo, "merge-base", "--is-ancestor", "refs/heads/" + base, "refs/remotes/origin/" + base]):
            raise ItmError("The local branch %s has commits that are not in origin/%s. Sort it out before branching."
                           % (base, base))
        if git.out(["-C", repo, "symbolic-ref", "--quiet", "--short", "HEAD"]) == base:
            git.must(["-C", repo, "merge", "--ff-only", "--quiet", "origin/" + base])
        else:
            git.must(["-C", repo, "update-ref", "refs/heads/" + base, "refs/remotes/origin/" + base])

    start = base if has_local else "origin/" + base
    if not has_local and not has_remote:
        raise ItmError("The base branch %s was not found in %s." % (base, repo.name))
    git.must(["-C", repo, "switch", "--quiet", "--no-track", "--create", branch, start])

    save_plan(repo, branch, base, task, refs)
    short = git.out(["-C", repo, "rev-parse", "--short", "HEAD"])
    info("Branch %s created in %s from %s (%s)." % (branch, repo.name, start, short))
    _show_plan(base, task, refs)
    if not args.offline:
        removed = clean_merged(root, repo, cfg, base)
        if removed:
            info("Merged branches, deleted: %s" % ", ".join(removed))
    return 0


def _clone_is_free(repo):
    """Without --worktree: refuse if the clone has untracked files, which git
    would carry to the new branch."""
    loose = untracked_files(repo)
    if loose:
        raise ItmError("The clone %s has %d untracked file(s) (%s%s): %s." % (
            repo.name, len(loose), ", ".join(loose[:3]), ", ..." if len(loose) > 3 else "",
            ANOTHER_SESSION % repo.name))


def _branch_in_use_is_free(repo, base):
    """Without --worktree: refuse if the branch in use has commits that are
    not in origin/<base> (work that was not merged). A merged one, or the
    default branch, does not."""
    current = git.out(["-C", repo, "symbolic-ref", "--quiet", "--short", "HEAD"])
    if current == base:
        return
    remote = "refs/remotes/origin/" + base
    if not git.ok(["-C", repo, "show-ref", "--verify", "--quiet", remote]):
        return
    # A detached HEAD too: switching would leave its commits only in the reflog.
    if not git.ok(["-C", repo, "merge-base", "--is-ancestor", "HEAD", remote]):
        raise ItmError("The clone %s is on %s, with commits that are not in origin/%s: %s." % (
            repo.name, current or "a detached HEAD", base, ANOTHER_SESSION % repo.name))


def save_plan(repo, branch, base, task, refs):
    """Base, target, task and references in the configuration of the branch,
    for itm push."""
    prefix = "branch.%s." % branch
    git.must(["-C", repo, "config", "--local", prefix + "itmbase", base])
    git.must(["-C", repo, "config", "--local", prefix + "itmtarget", base])
    git.must(["-C", repo, "config", "--local", prefix + "itmtask", task])
    if refs:
        git.must(["-C", repo, "config", "--local", prefix + "itmrefs", " ".join(refs)])


def _show_plan(target, task, refs):
    info("PR target : %s" % target)
    info("Task      : %s" % task)
    for ref in refs:
        info("Reference : %s" % ref)


def _check_worktree(root, repo, branch):
    """The issue number of the branch, if its worktree can be created;
    otherwise ItmError."""
    number = issue_number(branch)
    if not number:
        raise ItmError("With --worktree the branch starts with the issue number: fix/<n>-<slug> or "
                       "feature/<n>-<slug> (not %s)." % branch)
    target = worktree_dir(root, repo.name, number)
    if target.exists() or target.is_symlink():
        raise ItmError("The worktree %s@%s already exists (%s)." % (repo.name, number, target))
    for w in worktrees(repo):
        if same_path(w["path"], target):
            raise ItmError("git still has the worktree %s registered, although its folder is gone. If nothing is "
                           "left there: git -C %s worktree prune." % (target, repo))
    branches = git.out(["-C", repo, "for-each-ref", "--format=%(refname:short)", "refs/heads"])
    if branches is None:
        raise ItmError("The branches of %s could not be listed." % repo.name)
    for other in branches.splitlines():
        if issue_number(other) == number:
            raise ItmError("There is already a branch for issue %s in %s: %s. One issue, one branch."
                           % (number, repo.name, other))
    return number


def _create_worktree(root, cfg, repo, number, branch, base, task, refs, offline):
    """The branch in repos/.wt/<repo>-<n>, from origin/<base>, without
    touching the clone."""
    start = "origin/" + base
    if not git.ok(["-C", repo, "show-ref", "--verify", "--quiet", "refs/remotes/" + start]):
        raise ItmError("There is no %s in %s: the worktree comes from the default branch of the remote."
                       % (start, repo.name))
    target = worktree_dir(root, repo.name, number)
    name = "%s@%s" % (repo.name, number)
    target.parent.mkdir(parents=True, exist_ok=True)
    git.must(["-C", repo, "worktree", "add", "--quiet", "--no-track", "-b", branch, str(target), start],
             message="The worktree %s could not be created." % target)
    save_plan(repo, branch, base, task, refs)

    short = git.out(["-C", target, "rev-parse", "--short", "HEAD"])
    info("Branch %s created in the worktree %s from %s (%s)." % (branch, name, start, short))
    info("Folder    : %s" % target)
    _show_plan(base, task, refs)
    copied = copy_local_files(repo, target)
    if copied:
        info("Local files copied from the clone (not shown): %s" % ", ".join(copied))
    info("The other commands take it as %s (itm commit %s ...). What is installed, such as node_modules, is not "
         "shared: install it in the worktree." % (name, name))
    if not offline:
        removed = clean_merged(root, repo, cfg, base)
        if removed:
            info("Merged branches, deleted: %s" % ", ".join(removed))
    return 0


def copy_local_files(repo, target):
    """Copy from the clone to the worktree the local files that git ignores
    and that set up the environment, without reading or showing them. One
    that is already there is not overwritten; links are not followed.
    Returns their paths."""
    listing = git.out(["-C", repo, "-c", "core.quotePath=false", "ls-files", "--others", "--ignored",
                       "--exclude-standard", "--directory"]) or ""
    copied = []
    for rel in listing.splitlines():
        if not rel or rel.endswith("/") or not LOCAL_FILES.search(rel):
            continue
        source, final = Path(repo) / rel, Path(target) / rel
        if source.is_symlink() or not source.is_file() or final.exists() or final.is_symlink():
            continue
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(source), str(final))
        copied.append(rel)
    return copied
