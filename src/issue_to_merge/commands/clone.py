"""Clone repos of the GitHub account (ITM_GITHUB_OWNER) into the work folder,
ready to work.

  itm clone <repo> [<repo> ...]
  itm clone <owner>/<repo>        one of another account you collaborate on
  itm clone <repo> --url <url>    another origin (one repo at a time)

Each repo lands in repos/<repo> with the identity of the work folder, the
hooks on and, over SSH (ITM_GIT_PROTOCOL, the default), the ssh command that
talks to the agent. The URL is git@github.com:<owner>/<repo>.git over SSH, or
https://github.com/<owner>/<repo>.git over HTTPS (Git Credential Manager). A
URL with a token is never built. If the repo was already cloned, only its
identity, hooks and SSH are put in order.

A repo of another account goes as owner/repo and lands in repos/<repo>: the
other commands name it by its folder. In that repo the cleanup of merged
branches deletes nothing on GitHub (cleanup.py).

Cloning is an action the agent confirms with the person first.
"""
import re
import shutil

from .. import catalog, config, github
from .. import gitutil as git
from ..base import ItmError, info, warn
from ..config import OWNER_RE
from ..hooks import write_hooks
from ..repos import (REPO_NAME_RE, REPOS, WORK_FOLDER, WORKTREES, apply_identity, apply_ssh, flow_summary,
                     install_hooks, repos_dir, resolve_repo, ssh_command)


def configure(parser):
    parser.add_argument("repos", nargs="+", metavar="repo", help="the name, or owner/repo for another account")
    parser.add_argument("--url", help="clone from another URL (one repo only)")


def clone_url(owner, name, protocol):
    if protocol == "https":
        return "https://github.com/%s/%s.git" % (owner, name)
    return "git@github.com:%s/%s.git" % (owner, name)


# A URL with a user (and maybe a password or token) before the host. The
# SSH forms git@host:owner/repo and ssh://git@host/... carry no secret.
USERINFO = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/@]*@")


def check_url(url):
    """Refuse a URL with credentials in it: git would keep it in the
    configuration of the clone. It is not shown."""
    if USERINFO.match(url) and not url.startswith("ssh://git@"):
        raise ItmError("The --url has a user or credentials before the host: it is not used (and not shown). Give "
                       "it without them; git asks its credential helper.")


def split_request(text, own):
    """(owner, repo) of "repo" (the own account) or "owner/repo". Both are
    checked with GitHub's format before they go into a URL or a folder."""
    owner, _, name = text.rpartition("/")
    owner = owner or own
    if not REPO_NAME_RE.match(name) or name in (".", "..") or name.lower() == WORKTREES:
        raise ItmError("%r is not a repo name." % text)
    if name == WORK_FOLDER:
        raise ItmError("%s is the reserved name of the work folder's own repo: no repo of %s can take it."
                       % (name, REPOS))
    if owner and not OWNER_RE.match(owner):
        raise ItmError("%r is not a GitHub account name." % owner)
    return owner, name


def _same_origin(target, owner, name, url):
    """Refuse if the folder already cloned is another repo than the one asked
    for (other/demo when repos/demo is the own account's, or the other way
    round): the commands would act on the other one. A remote that is not
    GitHub (cloned with --url) is not compared."""
    if url or not github.is_github_remote(target):
        return
    try:
        have_owner, have_name = github.repo_slug(target)
    except ItmError:
        return
    if (have_owner.lower(), have_name.lower()) != (owner.lower(), name.lower()):
        raise ItmError("repos/%s is already a clone of %s/%s, not of %s/%s: it is not touched. To have both, one has "
                       "to go in another folder (with --url)." % (name, have_owner, have_name, owner, name))


def execute(args):
    root = config.require_root()
    cfg = config.load(root)
    if args.url and len(args.repos) > 1:
        raise ItmError("--url takes one repo per run.")
    if args.url:
        check_url(args.url)
    config.require_config(cfg)
    write_hooks(root)

    failed = 0
    for asked in args.repos:
        if args.url and "/" in asked:
            raise ItmError("With --url, give only the name of the folder: %s." % asked)
        owner, name = split_request(asked, cfg.github_owner or "")
        foreign = "/" in asked and owner.lower() != (cfg.github_owner or "").lower()
        target = repos_dir(root) / name
        entry = None if foreign else catalog.entry(root, name)

        if (target / ".git").exists():
            _same_origin(target, owner, name, args.url)
            info("%s: already cloned." % name)
        else:
            if target.exists() or target.is_symlink():
                raise ItmError("%s exists and is not a git repo. Look at it by hand." % target)
            if not args.url and not foreign:
                owner = config.require_github_owner(cfg)
                if not entry:
                    warn("%s is not in %s; cloning it anyway from %s." % (name, catalog.CATALOG, owner))
            if foreign:
                info("%s is of another account (%s): it lands in repos/%s, and the cleanup does not delete its "
                     "branches on GitHub." % (asked, owner, name))
            source = args.url or clone_url(owner, name, cfg.git_protocol)
            ssh = ["-c", "core.sshCommand=" + ssh_command()] if cfg.git_protocol == "ssh" and ssh_command() else []
            target.parent.mkdir(parents=True, exist_ok=True)
            info("Cloning %s..." % name)
            if git.passthrough(git.net_args(cfg) + ssh + ["clone", "--quiet", "--", source, target],
                               env=git.quiet_env()) != 0:
                # A clone that was cut can leave the folder empty: removed only if it is empty.
                if target.is_dir() and not any(target.iterdir()):
                    shutil.rmtree(str(target), ignore_errors=True)
                warn("%s could not be cloned. Over SSH, \"Permission denied (publickey)\" means the key is not in the "
                     "ssh-agent. If the repo does not exist or you have no access, GitHub answers as if it did not "
                     "exist." % name)
                failed += 1
                continue

        repo = resolve_repo(root, name)
        apply_identity(repo, cfg)
        install_hooks(root, repo)
        apply_ssh(repo, cfg)
        if not git.ok(["-C", repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"]):
            git.run(git.net_args(cfg) + ["-C", repo, "remote", "set-head", "origin", "--auto"], env=git.quiet_env())

        info("  folder      : %s" % repo)
        info("  flow        : %s" % flow_summary(repo))
        info("  branch      : %s" % (git.out(["-C", repo, "symbolic-ref", "--quiet", "--short", "HEAD"])
                                     or "detached HEAD"))
        if entry:
            info("  description : %s" % catalog.field(entry, 3))
        info("  identity    : %s (local) + issue-to-merge hooks%s"
             % (cfg.git_email, " + SSH with the agent" if ssh_command() and cfg.git_protocol == "ssh" else ""))
    return 1 if failed else 0
