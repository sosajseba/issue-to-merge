"""The autopilot: a script, not an agent, that takes approved issues and runs
one agent session per issue up to the pull request or the merge, behind the
same controls as a manual session.

  itm autopilot status            what would be taken, what waits and why (read-only)
  itm autopilot task <n>          the issue as a session reads it: body and approvers' comments
  itm autopilot setup <repo>      the labels the repo is missing, created after a confirmation
  itm autopilot permission --root <folder>   the permission hook of a Claude Code session (the agent calls it)
  itm autopilot finish <n> --merged <pr>     how a session ends: its pull request was merged
  itm autopilot finish <n> --needs-person "<reason>"
                                             or what it cannot decide or do on its own
  itm autopilot logs <repo>@<n> [--follow]  the output of a session without a screen
                                             (ITM_AUTOPILOT_LAUNCHER=headless); one in tmux
                                             is seen with `tmux attach -t itm-autopilot`

The sessions are started through a launcher (tmux, or headless), which runs
`itm autopilot _run <repo>@<n>`: the wrapper that sets the session marker and
starts the agent with an argument list, never through a shell. It is not run
by hand.

The repos, their approvers and the global settings are in
catalog/autopilot.tsv and itm.env (`itm autopilot status --help` lists
them). `permission` and `finish` are only for a session the autopilot
launched (ITM_AUTOPILOT_SESSION=<repo>@<n>): outside one, the hook decides
nothing and finish is refused. `itm autopilot <subcommand> --help` explains
each one.
"""
import argparse
import importlib

# name: (module, relative to issue_to_merge, one-line help). The order is the
# one of --help. A module has configure_<name>(parser) and execute_<name>(args)
# or, when it is only that subcommand, configure(parser) and execute(args).
# A new subcommand is a module and a row here.
SUBCOMMANDS = {
    "status": ("autopilot.status", "what would be taken, what waits and why; read-only"),
    "task": ("autopilot.task", "the issue as a session reads it: the body and only the approvers' comments"),
    "setup": ("autopilot.setup", "the labels a repo is missing, created after a confirmation"),
    "permission": ("agents", "the permission hook of an autopilot session (the agent calls it)"),
    "finish": ("finish", "how an autopilot session ends: --merged <pr> or --needs-person <reason>"),
    "logs": ("launchers", "the output of a session without a screen; --follow until it ends"),
    # The wrapper the launcher starts: not listed in the help.
    "_run": ("launchers", None),
}


def _module(name):
    return importlib.import_module(".." + SUBCOMMANDS[name][0], __package__)


def _function(name, kind):
    module = _module(name)
    specific = getattr(module, "%s_%s" % (kind, name.replace("-", "_")), None)
    return module, specific or getattr(module, kind)


def configure(parser):
    subparsers = parser.add_subparsers(dest="subcommand", metavar="<subcommand>")
    subparsers.required = True
    for name, (_, summary) in SUBCOMMANDS.items():
        module, configure_it = _function(name, "configure")
        if summary is None:
            # Not run by hand (the wrapper a launcher starts): not in the help.
            sub = subparsers.add_parser(name, help=argparse.SUPPRESS)
        else:
            # A module of its own gives its docstring as the help; a shared one, the summary.
            own = not hasattr(module, "configure_" + name.replace("-", "_"))
            sub = subparsers.add_parser(name, help=summary, description=module.__doc__ if own else summary,
                                        formatter_class=argparse.RawDescriptionHelpFormatter)
        configure_it(sub)


def execute(args):
    return _function(args.subcommand, "execute")[1](args)
