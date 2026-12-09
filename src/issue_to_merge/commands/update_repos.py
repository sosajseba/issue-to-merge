"""Bring the local copies of the repos of the work folder up to date.

  itm update-repos                  every repo in repos/
  itm update-repos <repo> [...]     only those
  itm update-repos --prefix <p>     the ones whose name starts with <p>
  itm update-repos --dry-run        only report

It only fast-forwards where it is safe: it never merges or rebases, and never
touches a tree with uncommitted changes (untracked files do not count: a
fast-forward does not overwrite them, and git refuses if one collides with
one that arrives). Those cases are reported for the person to resolve.

It also cleans up the merged work branches, locally and on the remote
(cleanup.py). If the branch in use is one of them and has no changes, it
goes back to the default branch, fast-forwards it and deletes the branch:
after a pull request is merged nobody switches branches by hand. And it
deletes on GitHub the merged branches left only on the remote, with no local
copy. On the remote, only in a repo of the own account: in another
account's, only the local copies go.

Even when the clone is skipped (uncommitted changes or a detached HEAD), it
fetches and cleans up its worktrees per issue (repos/.wt/) whose branch was
merged: clean, pushed and with no commits outside the default branch. Of the
clone nothing is touched: neither its branch, nor its files, nor its other
branches. A worktree with changes, with commits outside the default branch,
with an ignored local configuration file that is not an unchanged copy of
the clone's (.env, *.env, *.local) or with a mutate lock held stays; other
ignored files (node_modules/, build output) are regenerable and go with it.
"""
from .. import config
from .. import gitutil as git
from ..base import ItmError, info
from ..cleanup import clean_merged, clean_merged_remote, current_is_merged
from ..repos import (default_branch, is_work_folder_name, list_repos, resolve_repo, tracked_changes, worktree_of,
                     worktrees)


def configure(parser):
    parser.add_argument("repos", nargs="*", metavar="repo")
    parser.add_argument("--prefix", help="only the repos whose name starts with this")
    parser.add_argument("--dry-run", action="store_true", help="only report")


def _row(name, branch, result):
    info("%-40s %-34s %s" % (name, branch, result))


def _fetch(repo, cfg):
    return git.ok(git.net_args(cfg) + ["-C", repo, "fetch", "--prune", "--quiet", "origin"], env=git.quiet_env())


def _only_worktrees(root, repo, cfg, dry_run):
    """With the clone skipped, clean up only its merged worktrees. Without
    worktrees, in a dry run or without a fetch, it does nothing."""
    if dry_run or not worktrees(repo):
        return []
    if not _fetch(repo, cfg):
        return []
    main = default_branch(repo)
    return clean_merged(root, repo, cfg, main, only_worktrees=True) if main else []


def _worktrees_note(removed):
    return "merged worktree(s) removed: %s; " % ", ".join(removed) if removed else ""


def update(root, repo, cfg, dry_run):
    """(result, deleted branches): result is updated, uptodate, skipped or
    failed."""
    name = repo.name
    branch = git.out(["-C", repo, "symbolic-ref", "--quiet", "--short", "HEAD"])
    if not branch:
        removed = _only_worktrees(root, repo, cfg, dry_run)
        _row(name, "(detached)", _worktrees_note(removed) + "SKIPPED: detached HEAD")
        return "skipped", removed
    changes = tracked_changes(repo)
    if changes is None or changes:
        removed = _only_worktrees(root, repo, cfg, dry_run)
        _row(name, branch, _worktrees_note(removed) + "SKIPPED: uncommitted changes (or unreadable state)")
        return "skipped", removed
    if not _fetch(repo, cfg):
        _row(name, branch, "FAILED: origin could not be fetched")
        return "failed", []

    main = default_branch(repo)
    removed, note = [], ""
    if main and dry_run:
        if branch != main and current_is_merged(repo, cfg, main):
            _row(name, branch, "pending: already merged, it would go to %s and delete it" % main)
            return "updated", []
    elif main:
        removed = clean_merged(root, repo, cfg, main, allow_switch=True) + clean_merged_remote(repo, cfg)
        if branch in removed:
            note = "%s merged: now on %s; " % (branch, main)
            branch = main

    upstream = git.out(["-C", repo, "rev-parse", "--abbrev-ref", "@{upstream}"])
    if not upstream:
        _row(name, branch, note + "SKIPPED: the branch does not follow a remote one")
        return "skipped", removed
    counts = (git.out(["-C", repo, "rev-list", "--left-right", "--count", "HEAD..." + upstream]) or "").split()
    if len(counts) != 2:
        _row(name, branch, note + "FAILED: how far it is from %s could not be read" % upstream)
        return "failed", removed
    ahead, behind = counts
    if ahead == "0" and behind == "0":
        _row(name, branch, note + "up to date")
        return "uptodate", removed
    if ahead != "0":
        _row(name, branch, note + "SKIPPED: %s commit(s) not pushed, %s behind" % (ahead, behind))
        return "skipped", removed
    if dry_run:
        _row(name, branch, "pending: %s commit(s) behind" % behind)
        return "updated", removed
    if git.ok(["-C", repo, "merge", "--ff-only", "--quiet", upstream]):
        _row(name, branch, note + "UPDATED: +%s commit(s)" % behind)
        return "updated", removed
    _row(name, branch, note + "FAILED: the fast-forward could not be applied")
    return "failed", removed


def execute(args):
    root = config.require_root()
    cfg = config.load(root)
    if args.repos:
        dirs = []
        for name in args.repos:
            if is_work_folder_name(name):
                raise ItmError("%s is the work folder: it is brought up to date, and its merged branches and "
                               "worktrees cleaned up, by itm update." % name)
            repo = resolve_repo(root, name)
            if worktree_of(root, repo):
                info("%s is a worktree: its clone is updated instead (itm update-repos %s)." % (name, name.split("@")[0]))
                repo = resolve_repo(root, name.split("@")[0])
            dirs.append(repo)
    else:
        dirs = [d for d in list_repos(root) if not args.prefix or d.name.startswith(args.prefix)]

    _row("REPO", "BRANCH", "RESULT")
    info("-" * 94)
    counts = {"updated": 0, "uptodate": 0, "skipped": 0, "failed": 0}
    cleaned = []
    for repo in dirs:
        result, removed = update(root, repo, cfg, args.dry_run)
        counts[result] += 1
        if removed:
            cleaned.append("%s (%s)" % (repo.name, ", ".join(removed)))

    info("\n%d updated, %d up to date, %d skipped, %d failed."
         % (counts["updated"], counts["uptodate"], counts["skipped"], counts["failed"]))
    if cleaned:
        info("Merged branches, deleted: %s" % "; ".join(cleaned))
    return 1 if counts["failed"] else 0
