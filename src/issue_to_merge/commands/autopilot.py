"""The autopilot: a script, not an agent, that takes approved issues and runs
one agent session per issue up to the pull request or the merge, behind the
same controls as a manual session.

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

`permission` and `finish` are only for a session the autopilot launched
(ITM_AUTOPILOT_SESSION=<repo>@<n>): outside one, the hook decides nothing
and finish is refused.
"""
import argparse
import importlib

# action: (module, one-line help). Each module has configure_<action>(parser)
# and execute_<action>(args); only the one of the requested action is used.
ACTIONS = {
    "permission": ("agents", "the permission hook of an autopilot session (the agent calls it)"),
    "finish": ("finish", "how an autopilot session ends: --merged <pr> or --needs-person <reason>"),
    "logs": ("launchers", "the output of a session without a screen; --follow until it ends"),
    # The wrapper the launcher starts: not listed in the help.
    "_run": ("launchers", None),
}


def _module(action):
    return importlib.import_module(".." + ACTIONS[action][0], __package__)


def configure(parser):
    actions = parser.add_subparsers(dest="action", metavar="<action>")
    actions.required = True
    for action, (_, summary) in ACTIONS.items():
        if summary is None:
            sub = actions.add_parser(action, help=argparse.SUPPRESS)
        else:
            sub = actions.add_parser(action, help=summary, description=summary)
        getattr(_module(action), "configure_" + action.replace("-", "_"))(sub)


def execute(args):
    return getattr(_module(args.action), "execute_" + args.action.replace("-", "_"))(args)
