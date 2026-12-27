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

The work folder's own repo goes by the reserved name work-folder:

  itm branch work-folder --branch feature/<slug> --task "<what is done>" --worktree

With --worktree its branch goes to .itm/wt/<slug> (<slug> is what follows
feature/, fix/ or hotfix/), so the work folder does not switch branch while
other sessions read its rules, and the other commands take it as
work-folder@<slug>. Nothing is copied into it. itm update removes it, clean,
once its branch is merged.
"""
import shutil
from pathlib import Path

from .. import config, session
from .. import gitutil as git
from ..base import ItmError, info
from ..cleanup import clean_merged, clean_merged_remote
from ..repos import (LOCAL_FILES, WORK_FOLDER, WORK_FOLDER_WT_NAME_RE, WORK_FOLDER_WT_SLUG_RE, branch_example,
                     branch_is_allowed_work, branch_is_protected, ensure_repo_config, issue_number, require_clean,
                     require_default_branch, resolve_repo, same_path, untracked_files, work_folder_worktrees_dir, worktree_dir, worktree_of,
                     worktrees)

ANOTHER_SESSION = ("the clone may belong to another session: it is not moved. Create the branch in its own worktree, "
                   "with itm branch %s --branch fix/<n>-<slug> --task ... --worktree")


def configure(parser):
    # Not required for argparse: without them, execute() answers with a
    # complete command, not with a bare usage line.
    parser.add_argument("repo", nargs="?")
    parser.add_argument("--branch", help="feature/<slug>, fix/<slug> or hotfix/<slug> (required)")
    parser.add_argument("--task", help="what is done on the branch (required)")
    parser.add_argument("--ref", action="append", default=[], help="a reference file (can be repeated)")
    parser.add_argument("--offline", action="store_true", help="without fetch: the base may be old")
    parser.add_argument("--worktree", action="store_true",
                        help="the branch in its own worktree, repos/.wt/<repo>-<n> (.itm/wt/<slug> for the work "
                             "folder), without touching the clone")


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


def _require_arguments(args):
    """Without the repo, --branch or --task: an error with a complete command."""
    missing = [name for name, value in (("the repo", args.repo), ("--branch", args.branch), ("--task", args.task))
               if value is None]
    if not missing:
        return
    repo = args.repo or "<repo>"
    lines = ["itm branch needs %s. A complete command:" % " and ".join(missing),
             "  " + branch_example(repo, args.branch, args.task, args.worktree)]
    if not args.worktree:
        own = args.branch if repo == WORK_FOLDER or issue_number(args.branch or "") else "feature/<n>-<slug>"
        lines += ["With other sessions on the same repo, in its own worktree%s:"
                  % ("" if repo == WORK_FOLDER else " (<n> is the issue number)"),
                  "  " + branch_example(repo, own, args.task, True)]
    raise ItmError("\n".join(lines))


def execute(args):
    _require_arguments(args)
    session.require_repo(args.repo, "itm branch")
    root = config.require_root()
    cfg = config.load(root)
    branch, task = args.branch, args.task
    if not task.strip():
        raise ItmError("Describe the task with --task.")
    refs = _references(root, args.ref)

    repo = resolve_repo(root, args.repo)
    if worktree_of(root, repo) or WORK_FOLDER_WT_NAME_RE.match(args.repo):
        raise ItmError("%s is a worktree: a branch is created from its repo (itm branch %s ...)."
                       % (args.repo, args.repo.split("@")[0]))
    label = WORK_FOLDER if args.repo == WORK_FOLDER else repo.name
    if branch_is_protected(branch):
        raise ItmError("%s is not valid as a work branch." % branch)
    if not branch_is_allowed_work(branch):
        raise ItmError("%s does not follow the policy: use feature/*, fix/* or hotfix/* without spaces." % branch)
    if not git.ok(["-C", repo, "check-ref-format", "--branch", branch]):
        raise ItmError("%s is not a valid branch name for git." % branch)
    if git.ok(["-C", repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch]):
        raise ItmError("The branch %s already exists in %s." % (branch, label))
    if not args.worktree:
        target = None
    elif label == WORK_FOLDER:
        target = _check_work_folder_worktree(root, repo, branch)
    else:
        target = _check_worktree(root, repo, branch)
    ensure_repo_config(root, repo, cfg)
    if not args.worktree:
        require_clean(repo, allow_untracked=True)
        _clone_is_free(repo, label)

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
        return _create_worktree(root, cfg, repo, target, branch, base, task, refs, args.offline)
    _branch_in_use_is_free(repo, base, label)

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
        raise ItmError("The base branch %s was not found in %s." % (base, label))
    git.must(["-C", repo, "switch", "--quiet", "--no-track", "--create", branch, start])

    save_plan(repo, branch, base, task, refs)
    short = git.out(["-C", repo, "rev-parse", "--short", "HEAD"])
    info("Branch %s created in %s from %s (%s)." % (branch, label, start, short))
    _show_plan(base, task, refs)
    if not args.offline:
        removed = clean_merged(root, repo, cfg, base)
        if removed:
            info("Merged branches, deleted: %s" % ", ".join(removed))
    return 0


def _clone_is_free(repo, label):
    """Without --worktree: refuse if the clone has untracked files, which git
    would carry to the new branch."""
    loose = untracked_files(repo)
    if loose:
        raise ItmError("The clone %s has %d untracked file(s) (%s%s): %s." % (
            label, len(loose), ", ".join(loose[:3]), ", ..." if len(loose) > 3 else "",
            _another_session(label)))


def _branch_in_use_is_free(repo, base, label):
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
            label, current or "a detached HEAD", base, _another_session(label)))


def _another_session(label):
    if label == WORK_FOLDER:
        return ANOTHER_SESSION.replace("fix/<n>-<slug>", "feature/<slug>") % label
    return ANOTHER_SESSION % label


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


def _check_free(repo, target, name):
    """Refuse if the folder of the worktree exists or git still has it."""
    if target.exists() or target.is_symlink():
        raise ItmError("The worktree %s already exists (%s)." % (name, target))
    for w in worktrees(repo):
        if same_path(w["path"], target):
            raise ItmError("git still has the worktree %s registered, although its folder is gone. If nothing is "
                           "left there: git -C %s worktree prune." % (target, repo))


def _check_work_folder_worktree(root, repo, branch):
    """(target, name) of the worktree of a branch of the work folder,
    .itm/wt/<slug>, if it can be created; otherwise ItmError."""
    slug = branch.split("/", 1)[1]
    if not WORK_FOLDER_WT_SLUG_RE.match(slug):
        raise ItmError("With --worktree the branch of the work folder is feature/<slug>, fix/<slug> or hotfix/<slug>, "
                       "with a slug of letters, digits, ., _ and - and no other /: not %s." % branch)
    target = work_folder_worktrees_dir(root) / slug
    name = "%s@%s" % (WORK_FOLDER, slug)
    _check_free(repo, target, name)
    return target, name


def _check_worktree(root, repo, branch):
    """(target, name) of the worktree of the issue of the branch, if it can be
    created; otherwise ItmError."""
    number = issue_number(branch)
    if not number:
        raise ItmError("With --worktree the branch starts with the issue number: fix/<n>-<slug> or "
                       "feature/<n>-<slug> (not %s)." % branch)
    target = worktree_dir(root, repo.name, number)
    _check_free(repo, target, "%s@%s" % (repo.name, number))
    branches = git.out(["-C", repo, "for-each-ref", "--format=%(refname:short)", "refs/heads"])
    if branches is None:
        raise ItmError("The branches of %s could not be listed." % repo.name)
    for other in branches.splitlines():
        if issue_number(other) == number:
            raise ItmError("There is already a branch for issue %s in %s: %s. One issue, one branch."
                           % (number, repo.name, other))
    return target, "%s@%s" % (repo.name, number)


def _create_worktree(root, cfg, repo, place, branch, base, task, refs, offline):
    """The branch in its worktree (`place`: target and name), from
    origin/<base>, without touching the clone."""
    target, name = place
    work_folder = name.startswith(WORK_FOLDER + "@")
    start = "origin/" + base
    if not git.ok(["-C", repo, "show-ref", "--verify", "--quiet", "refs/remotes/" + start]):
        raise ItmError("There is no %s in %s: the worktree comes from the default branch of the remote."
                       % (start, WORK_FOLDER if work_folder else repo.name))
    target.parent.mkdir(parents=True, exist_ok=True)
    git.must(["-C", repo, "worktree", "add", "--quiet", "--no-track", "-b", branch, str(target), start],
             message="The worktree %s could not be created." % target)
    save_plan(repo, branch, base, task, refs)

    short = git.out(["-C", target, "rev-parse", "--short", "HEAD"])
    info("Branch %s created in the worktree %s from %s (%s)." % (branch, name, start, short))
    info("Folder    : %s" % target)
    _show_plan(base, task, refs)
    # The work folder's ignored files are its personal state (.itm/), never copied.
    copied = [] if work_folder else copy_local_files(repo, target)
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
