"""Entry point of issue-to-merge (and itm): dispatches each command to its
module in commands/.

Each module in commands/ has a docstring (the long help), configure(parser)
for its options and execute(args), which returns the exit code. Only the
module of the requested command is imported, so every command starts fast.
"""
import argparse
import importlib
import os
import sys

from . import __version__
from .base import ItmError, prepare_output

# name: (module, one-line help). The order is the one of --help.
COMMANDS = {
    "init": ("init", "create a work folder: local rules, catalog, knowledge and journal"),
    "hooks": ("hooks", "install the git hooks, identity and SSH in the repos, or show their state"),
    "show-config": ("show_config", "show configuration files with their values masked by an allow-list"),
    "catalog": ("catalog", "find repos in catalog/repos.tsv: search, list, groups"),
    "clone": ("clone", "clone a repo into repos/ with identity, hooks and SSH"),
    "branch": ("branch", "work branch from the up-to-date default branch, or in its own worktree"),
    "commit": ("commit", "commit in a repo of the work folder, with the diffstat first"),
    "push": ("push", "push the work branch and open the pull request; --dry-run checks without publishing"),
    "sync-main": ("sync_main", "bring the current default branch into the work branch"),
    "update": ("update", "pull the latest rules and journal and clean merged branches, at most every 30 minutes"),
    "update-repos": ("update_repos", "safe fast-forward of the clones and cleanup of merged branches"),
    "journal": ("journal", "commit and push the journal to a private remote, with a lock for parallel sessions"),
    "audit": ("audit", "search a whole repo, and its history, for credentials, leaks and agent configuration"),
    "ci": ("ci", "the CI of a pull request or a commit: runs, failed steps, log; rerun, wait for it or for the merge"),
    "merge": ("merge", "merge an own pull request, only if every control passes"),
    "classify": ("classify", "who merges a pull request by what it changes, and its evaluation"),
    "review": ("review", "publish a review on a pull request, anchored to the reviewed commit"),
    "issue": ("issue", "create an issue, with the policy applied to its text, and check it"),
    "comment": ("comment", "comment on an issue or a pull request, with the policy applied, and check it"),
    "read": ("read", "read a repo or a pull request without cloning it, with configuration masked"),
    "api": ("api", "query the GitHub API with the stored token; a write is confirmed with the person"),
    "mutate": ("mutate", "prove that a test catches a change: mutate a text, run the test, restore the file"),
    "local": ("local", "an HTTP request to this machine only (localhost, 127.0.0.1), instead of curl"),
    "pdf": ("pdf", "the text of a PDF, page by page, or the pages where a text appears"),
    "terraform-state": ("terraform_state", "Terraform state and outputs with the allow-list mask"),
    "usage": ("usage", "tokens consumed per model, day, project or session, from local transcripts"),
    "setup": ("setup", "identity and GitHub account of the work folder, in .itm/config.env"),
    "credentials": ("credentials", "which credentials exist, load one (in your own terminal) and verify them"),
    "doctor": ("doctor", "the state of the work folder, its repos, hooks, worktrees and locks, without network"),
    "instance": ("instance", "choose, reserve and prepare the instance of the local environment of a worktree"),
    "seed": ("seed", "apply a file to the instance of the local environment of a copy, with the repo's --seed"),
    "test": ("test", "run a repo's tests with its local test environment and the copy's instance"),
    "verify": ("verify", "see an interface change in the browser, on the local environment of a copy"),
    "measure": ("measure", "page load of a public site, desktop and mobile, first and second visit"),
    "report": ("report", "what was not right but did not stop the work, in one line: recorded, and the work goes on"),
    "codex": ("codex", "open a manual Codex session in the work folder, with the itm hook and its rules"),
    "sessions": ("sessions", "follow the sessions opened with the launcher: one line per change of state"),
    "agent-hook": ("agent_hook", "what the agent runs by itself in a manual session: the key rules, the branches"),
    "autopilot": ("autopilot", "the autopilot of approved issues: status, task, setup; in a session, permission, finish, report and logs"),
}


def _prog():
    name = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    name = os.path.splitext(name)[0]
    return name if name in ("itm", "issue-to-merge") else "itm"


def _usage(prog):
    lines = ["Usage: %s <command> [options]   (%s <command> --help for details)" % (prog, prog),
             "", "Commands:"]
    width = max(len(name) for name in COMMANDS)
    for name, (_, summary) in COMMANDS.items():
        lines.append("  %s  %s" % (name.ljust(width), summary))
    lines += ["", "Options:", "  --version  print the version and exit"]
    return "\n".join(lines)


# What the agent and the launcher run inside a session, not the session itself.
_INTERNAL = (["autopilot", "permission"], ["autopilot", "_run"])


def _session_time(argv):
    """Inside an autopilot session, how much of its hours cap is left, on
    stderr before the command runs: the session paces its work to it. Only
    information: anything that fails here is silent and the command runs."""
    from .session import current
    mark = current()
    if not mark or list(argv[:2]) in _INTERNAL:
        return
    try:
        from .autopilot.rounds import time_left
        from .config import find_root
        root = find_root()
        line = time_left(root, mark) if root else None
    except Exception:  # noqa: BLE001 - it never stops a command
        return
    if line:
        print(line, file=sys.stderr)


def main(argv):
    prepare_output()
    prog = _prog()

    if not argv or argv[0] in ("-h", "--help", "help"):
        print(_usage(prog))
        return 0 if argv else 1
    if argv[0] == "--version":
        print("issue-to-merge %s" % __version__)
        return 0

    name = argv[0]
    if name not in COMMANDS:
        print("Error: unknown command: %s\n" % name, file=sys.stderr)
        print(_usage(prog), file=sys.stderr)
        return 1

    module = importlib.import_module(".commands." + COMMANDS[name][0], __package__)
    parser = argparse.ArgumentParser(
        prog="%s %s" % (prog, name),
        description=module.__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    module.configure(parser)
    args = parser.parse_args(argv[1:])
    _session_time(argv)
    try:
        return module.execute(args)
    except ItmError as error:
        print("Error: %s" % error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


def run():
    """Console script entry point (issue-to-merge, itm)."""
    sys.exit(main(sys.argv[1:]))
