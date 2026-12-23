"""Automatic cleanup of the work branches that are already merged.

A work branch (feature/*, fix/*, hotfix/*) that was pushed and whose work is
already on the default branch of the remote is deleted on its own, locally
and on the remote: there is nothing to lose and nothing to ask.

It counts as merged if:
  - its tip is already in origin/<default> (merge commit or fast-forward), or
  - its remote branch no longer exists and GitHub says that a pull request
    of that branch was merged with that same tip (squash or rebase, which
    rewrite the commits).

A branch that was never pushed (work just started), one with commits that are
not on the default branch, and the current branch with uncommitted changes
are never touched (untracked files do not count: a branch switch does not
overwrite them). The remote copy is deleted only if it is still where the
last fetch saw it (--force-with-lease): if someone pushed to it since, it
stays.

A merged branch in use in a worktree per issue (repos/.wt/) is deleted only
if the worktree has nothing that would be lost and no mutate or instance
lock is held on it: first the worktree is removed, then its instance of the
local environment if it has one (instances.py, from the clone) and the
images of its issue (images.py), and only then the local and remote branches. If the worktree has something to lose
or cannot be removed, nothing is touched.

What would be lost (git worktree remove deletes ignored files without
asking):
  - uncommitted changes and untracked files keep the worktree;
  - an ignored local configuration file (the names itm branch copies from
    the clone: .env, .env.*, *.env, *.local; repos.LOCAL_FILES) keeps it
    unless the clone has the same file at the same path, byte for byte: a
    copy made by itm branch and left unchanged is not lost;
  - any other ignored file (node_modules/, build output, an instance's
    state such as .dev/) is regenerable and does not keep it. Inside an
    ignored folder, configuration files are looked for too (node_modules/
    is not searched: what a package ships is not local configuration).
If the ignored files cannot be listed or read, the worktree is kept.

A branch left only on the remote, with no local copy, is deleted if GitHub
says that a pull request of that branch was merged with that same tip
(clean_merged_remote). Being contained in the default branch is not enough: a
branch someone just pushed to start working is contained too.

On the remote, branches are deleted only in a repo of the own account
(ITM_GITHUB_OWNER, by the origin remote): in another account's repo where the
person collaborates, the branches may be other people's. There only the local
copies go, and clean_merged_remote touches nothing. If the owner of the remote
is not known (it is not GitHub), nothing is deleted there either.
"""
import filecmp
import os
from pathlib import Path

from . import github, images, instances, locks
from . import gitutil as git
from .base import ItmError, info
from .repos import LOCAL_FILES, branch_is_allowed_work, same_path, tracked_changes, worktree_of, worktrees


def _candidates(repo):
    """(branch, upstream, state) of the local work branches that follow a
    remote one."""
    listing = git.out(["-C", repo, "for-each-ref",
                       "--format=%(refname:short)%09%(upstream:short)%09%(upstream:track)", "refs/heads"]) or ""
    result = []
    for line in listing.splitlines():
        name, upstream, track = (line.split("\t") + ["", ""])[:3]
        if branch_is_allowed_work(name) and upstream:
            result.append((name, upstream, track))
    return result


def merged_on_github(repo, cfg, branch, tip):
    """True if a pull request of that branch was merged with that tip. Only
    for GitHub remotes; without a token or network it is not known, and the
    branch stays."""
    if not github.is_github_remote(repo):
        return False
    try:
        owner, name = github.repo_slug(repo)
        pulls = github.client(cfg).get("repos/%s/%s/pulls" % (owner, name),
                                       {"state": "closed", "head": "%s:%s" % (owner, branch), "per_page": 20})
    except ItmError:
        return False
    return any(p.get("merged_at") and (p.get("head") or {}).get("sha") == tip
               for p in pulls or [] if isinstance(p, dict))


def _is_merged(repo, cfg, branch, track, target):
    tip = git.out(["-C", repo, "rev-parse", "refs/heads/" + branch])
    if not tip:
        return False
    if git.ok(["-C", repo, "merge-base", "--is-ancestor", tip, target]):
        return True
    return track == "[gone]" and merged_on_github(repo, cfg, branch, tip)


def own_remote(repo, cfg):
    """True if origin is a GitHub repo of the own account (ITM_GITHUB_OWNER).
    Without an account configured or with a remote that is not recognized,
    False: nothing is deleted on the remote."""
    if not cfg.github_owner or not github.is_github_remote(repo):
        return False
    try:
        owner, _ = github.repo_slug(repo)
    except ItmError:
        return False
    return owner.lower() == cfg.github_owner.lower()


def _delete_remote(repo, cfg, remote_branch, remote_tip):
    """Delete the branch on origin only if it is still at remote_tip. False
    without network or permission."""
    pushed = git.run(git.net_args(cfg) + ["-C", repo, "push", "--quiet",
                                          "--force-with-lease=%s:%s" % (remote_branch, remote_tip),
                                          "origin", "--delete", remote_branch], env=git.quiet_env())
    return pushed.returncode == 0


def current_is_merged(repo, cfg, main):
    """True if the current branch is a work branch, was pushed and is already
    merged into origin/<main>, with the criteria of clean_merged. Touches
    nothing."""
    target = "refs/remotes/origin/" + main
    if not git.ok(["-C", repo, "show-ref", "--verify", "--quiet", target]):
        return False
    current = git.out(["-C", repo, "symbolic-ref", "--quiet", "--short", "HEAD"])
    for branch, _, track in _candidates(repo):
        if branch == current:
            return _is_merged(repo, cfg, branch, track, target)
    return False


def clean_merged(root, repo, cfg, main, allow_switch=False, only_worktrees=False):
    """Delete the work branches already merged into origin/<main>, locally and
    on the remote. With allow_switch, if the current branch is merged and has
    no changes, switch to <main> before deleting it. With only_worktrees, only
    those in use in a worktree per issue (with their worktree): the rest of
    the clone is not touched, for when it is skipped because of uncommitted
    changes or a detached HEAD. Returns the deleted branches."""
    target = "refs/remotes/origin/" + main
    if not git.ok(["-C", repo, "show-ref", "--verify", "--quiet", target]):
        return []
    current = git.out(["-C", repo, "symbolic-ref", "--quiet", "--short", "HEAD"])
    # A worktree whose folder is gone has nothing to lose: without pruning it,
    # git does not let its branch be deleted.
    git.run(["-C", repo, "worktree", "prune"])
    in_worktree = {w["branch"]: w["path"] for w in worktrees(repo)
                   if w["branch"] and not same_path(w["path"], repo)}
    removed = []
    own = own_remote(repo, cfg)
    for branch, upstream, track in _candidates(repo):
        if only_worktrees and (branch == current or branch not in in_worktree):
            continue
        tip = git.out(["-C", repo, "rev-parse", "refs/heads/" + branch])
        if not tip or not _is_merged(repo, cfg, branch, track, target):
            continue

        if branch == current:
            changes = tracked_changes(repo) if allow_switch else None
            if changes is None or changes:
                continue  # not allowed, status unreadable, or changes that would be lost
            if not git.ok(["-C", repo, "switch", "--quiet", main]):
                continue
        elif branch in in_worktree:
            if not remove_worktree(root, repo, in_worktree[branch]):
                continue

        remote_tip = git.out(["-C", repo, "rev-parse", "--verify", "--quiet", "refs/remotes/" + upstream])
        remote_branch = upstream[len("origin/"):] if upstream.startswith("origin/") else None
        # Only its own copy on the remote, and only a work branch: a local
        # branch that tracks origin/main never deletes main.
        if remote_tip and own and remote_branch == branch and branch_is_allowed_work(remote_branch):
            if remote_tip == tip or git.ok(["-C", repo, "merge-base", "--is-ancestor", remote_tip, target]):
                if not _delete_remote(repo, cfg, remote_branch, remote_tip):
                    continue  # no network or no permission: tried again next time
        # Deleted only if it is still at the tip that was found merged: a
        # commit made in the meantime is not lost.
        if git.run(["-C", repo, "update-ref", "-d", "refs/heads/" + branch, tip]).returncode == 0:
            removed.append(branch)
    return removed


def remove_worktree(root, repo, path):
    """Remove the worktree of a merged branch if it has nothing to lose
    (module docstring) and nobody is using it (a mutate or instance lock
    held). True if it was removed; otherwise nothing
    is touched."""
    found = worktree_of(root, path)
    if found and locks.held(root, "%s@%s" % found, "mutate") is not None:
        return False
    state = git.run(["-C", path, "status", "--porcelain"])
    if state.returncode != 0 or state.stdout.strip():
        return False
    # git worktree remove deletes ignored files without asking: only copies
    # of the clone's configuration and regenerable content may go.
    if not ignored_files_are_disposable(repo, path):
        return False
    if found and locks.held(root, "%s@%s" % found, instances.PREPARING_LOCK) is not None:
        return False
    # Without --force: git refuses by itself if something would be lost.
    if not git.ok(["-C", repo, "worktree", "remove", str(path)]):
        return False
    if found:
        images.remove(root, *found)
        _remove_instance(root, repo, "%s@%s" % found)
    return True


# Folders whose content is installed, never local configuration: not searched.
INSTALLED_DIRS = ("node_modules",)


def ignored_files_are_disposable(repo, path):
    """True if every ignored file of the worktree can be deleted without
    losing anything (module docstring): each local configuration file is a
    regular file equal to the clone's at the same path, and the rest is
    regenerable. False if one would be lost, or if they cannot be listed or
    read (fails closed)."""
    listing = git.run(["-C", path, "-c", "core.quotePath=false", "ls-files", "-z", "--others", "--ignored",
                       "--exclude-standard", "--directory"])
    if listing.returncode != 0:
        return False
    try:
        for rel in (entry for entry in listing.stdout.split("\0") if entry):
            for config in _local_config_files(Path(path), rel.rstrip("/"), rel.endswith("/")):
                if not _same_as_clone(Path(repo), Path(path), config):
                    return False
    except OSError:
        return False
    return True


def _local_config_files(path, rel, is_dir):
    """The local configuration files (relative paths, with /) of an ignored
    entry: the entry itself, or those inside an ignored folder, without
    following links or entering installed folders."""
    if not is_dir:
        return [rel] if LOCAL_FILES.search(rel) else []
    if rel.split("/")[-1] in INSTALLED_DIRS:
        return []
    found = []

    def fail(error):
        raise error

    for folder, dirs, files in os.walk(str(path / rel), onerror=fail):
        dirs[:] = [d for d in dirs if d not in INSTALLED_DIRS]
        base = Path(folder).relative_to(path).as_posix()
        names = files + [d for d in dirs if os.path.islink(os.path.join(folder, d))]
        found.extend(base + "/" + name for name in names if LOCAL_FILES.search(base + "/" + name))
    return found


def _same_as_clone(repo, path, rel):
    """True if the worktree's file is a regular file, not a link, and the
    clone has a regular file at the same path with the same bytes."""
    mine, theirs = path / rel, repo / rel
    for candidate in (mine, theirs):
        if candidate.is_symlink() or not candidate.is_file():
            return False
    return filecmp.cmp(str(mine), str(theirs), shallow=False)


def _remove_instance(root, repo, copy):
    """After a worktree is removed, its instance of the local environment
    (instances.py): `<script> --instance N --remove` in the clone (any copy
    can remove an instance, and the worktree is gone), then its reservation
    is dropped. Only after the removal: a worktree that stays keeps its
    instance. If the script fails, or the declaration cannot be read, it
    says so and the reservation stays, so the instance is not forgotten:
    the next reservation of that number starts with a --remove anyway.
    Without a reservation nothing runs: the default environment is never
    touched."""
    n, _ = instances.of_copy(root, copy)
    if not n:
        return
    try:
        declaration = instances.declared(root, copy.split("@")[0])
        proc = instances.run(repo, declaration, n, "--remove")
        ok, why = proc.returncode == 0, "exit %d" % proc.returncode
    except ItmError as error:
        ok, why = False, str(error)
    if ok:
        instances.release(root, copy)
        info("instance %d of %s removed with its worktree" % (n, copy))
    else:
        info("instance %d of %s could not be removed (%s): its reservation stays, and the next copy that takes "
             "number %d starts with a --remove" % (n, copy, why, n))


def _remote_only(repo):
    """(branch, tip) of the work branches of origin that no local branch has
    as a copy (neither with the same name nor as upstream)."""
    local = git.out(["-C", repo, "for-each-ref", "--format=%(refname:short)%09%(upstream:short)", "refs/heads"]) or ""
    known = set()
    for line in local.splitlines():
        name, upstream = (line.split("\t") + [""])[:2]
        known.add(name)
        if upstream.startswith("origin/"):
            known.add(upstream[len("origin/"):])
    listing = git.out(["-C", repo, "for-each-ref", "--format=%(refname)%09%(objectname)", "refs/remotes/origin"]) or ""
    result = []
    for line in listing.splitlines():
        ref, tip = (line.split("\t") + [""])[:2]
        branch = ref[len("refs/remotes/origin/"):]
        if branch_is_allowed_work(branch) and branch not in known:
            result.append((branch, tip))
    return result


def clean_merged_remote(repo, cfg, only=None):
    """Delete on origin the work branches with no local copy that GitHub says
    were merged with their current tip (with only, just that one). Returns the
    deleted ones. Without a token, without network, with a remote that is not
    GitHub or of another account, it deletes none."""
    removed = []
    if not own_remote(repo, cfg):
        return removed
    for branch, tip in _remote_only(repo):
        if only is not None and branch != only:
            continue
        if merged_on_github(repo, cfg, branch, tip) and _delete_remote(repo, cfg, branch, tip):
            removed.append(branch)
    return removed
