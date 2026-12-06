"""The autopilot: a script, not an agent, that takes approved issues and runs
one agent session per issue up to the pull request or the merge, behind the
same controls as a manual session.

  itm autopilot permission --root <folder>   the permission hook of a Claude Code session (the agent calls it)
  itm autopilot finish <n> --merged <pr>     how a session ends: its pull request was merged
  itm autopilot finish <n> --needs-person "<reason>"
                                             or what it cannot decide or do on its own

`permission` and `finish` are only for a session the autopilot launched
(ITM_AUTOPILOT_SESSION=<repo>@<n>): outside one, the hook decides nothing
and finish is refused.
"""
import importlib

# action: (module, one-line help). Each module has configure_<action>(parser)
# and execute_<action>(args); only the one of the requested action is used.
ACTIONS = {
    "permission": ("agents", "the permission hook of an autopilot session (the agent calls it)"),
    "finish": ("finish", "how an autopilot session ends: --merged <pr> or --needs-person <reason>"),
}


def _module(action):
    return importlib.import_module(".." + ACTIONS[action][0], __package__)


def configure(parser):
    actions = parser.add_subparsers(dest="action", metavar="<action>")
    actions.required = True
    for action, (_, summary) in ACTIONS.items():
        sub = actions.add_parser(action, help=summary, description=summary)
        getattr(_module(action), "configure_" + action.replace("-", "_"))(sub)


def execute(args):
    return getattr(_module(args.action), "execute_" + args.action.replace("-", "_"))(args)
