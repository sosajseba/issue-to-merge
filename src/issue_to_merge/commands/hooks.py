"""Identity, git hooks and SSH in the repos of the work folder.

  itm hooks <repo> [<repo> ...]     apply identity, hooks and SSH
  itm hooks --all                   to every repo in repos/
  itm hooks --status [<repo> ...]   only report (every repo if none is given)
  itm hooks --remove <repo>         give the repo back its own hooks

Applying writes the hooks into .itm/hooks/ of the work folder (with the
Python that runs this command) and only touches the local configuration of
each repo: user.email, user.name, core.hooksPath and, with git over SSH,
core.sshCommand. If the repo had hooks of its own (husky), they keep running
after the controls. Running it again is safe, and it is how the hooks are
brought up to date after an upgrade. A repo is a folder in repos/ or a
worktree <repo>@<n>.

What the hooks control: the identity of the work folder; commits and pushes
only on feature/*, fix/* or hotfix/* (creating main on an empty remote is the
one exception); no credentials or local paths in contents or messages; no
agent configuration copied into a repo (unless its profile is "agents").
"""
from .. import config
from .. import gitutil as git
from ..base import ItmError, info
from ..hooks import hooks_written, write_hooks
from ..repos import (NATIVE_HOOKS_KEY, apply_identity, apply_ssh, display_name, hooks_state, identity_state,
                     install_hooks, list_repos, resolve_repo, ssh_state, uninstall_hooks)


def configure(parser):
    parser.add_argument("repos", nargs="*", metavar="repo")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--all", action="store_true", help="every repo in repos/")
    mode.add_argument("--status", action="store_true", help="only report")
    mode.add_argument("--remove", action="store_true", help="give the repo back its own hooks")


def execute(args):
    root = config.require_root()
    cfg = config.load(root)
    mode = "status" if args.status else "remove" if args.remove else "apply"
    if args.all and args.repos:
        raise ItmError("Give repos or --all, not both.")
    if args.all or (mode == "status" and not args.repos):
        dirs = list_repos(root)
        if not dirs:
            info("There are no repos in repos/.")
            return 0
    elif args.repos:
        dirs = [resolve_repo(root, name) for name in args.repos]
    else:
        raise ItmError("Give at least one repo, or --all. See --help.")

    if mode == "apply":
        config.require_config(cfg)
        write_hooks(root)

    problems = 0
    for repo_dir in dirs:
        name = display_name(root, repo_dir)
        if mode == "apply":
            apply_identity(repo_dir, cfg)
            install_hooks(root, repo_dir)
            apply_ssh(repo_dir, cfg)
            native = git.out(["-C", repo_dir, "config", "--local", "--get", NATIVE_HOOKS_KEY])
            info("%-40s identity, hooks and SSH OK%s" % (name, " (chains %s)" % native if native else ""))
        elif mode == "status":
            identity, hooks, ssh = identity_state(repo_dir, cfg), hooks_state(root, repo_dir), ssh_state(repo_dir, cfg)
            if hooks == "ok" and not hooks_written(root):
                hooks = "not-written"
            info("%-32s identity=%-24s hooks=%-8s ssh=%s" % (name, identity, hooks, ssh))
            if identity != "ok" or hooks != "ok" or ssh == "missing":
                problems += 1
        else:
            uninstall_hooks(root, repo_dir)
            info("%-40s issue-to-merge hooks removed" % name)

    if mode == "status" and problems:
        info("\n%d repo(s) without identity, hooks or SSH in order. Fix them with: itm hooks --all" % problems)
        return 1
    return 0
