"""The autopilot: sessions of a coding agent that take issues to the merge.

  itm autopilot logs <repo>@<n> | <n> [--follow]
      The output of a session started without a screen
      (ITM_AUTOPILOT_LAUNCHER=headless). A session in tmux is seen with
      `tmux attach -t itm-autopilot`.

The sessions are started by the autopilot itself, through a launcher (tmux,
or headless), which runs `itm autopilot _run <repo>@<n>`: the wrapper that
sets the session marker (ITM_AUTOPILOT_SESSION) and starts the agent with an
argument list, never through a shell. It is not run by hand.
"""
import argparse
import sys

from .. import config, launchers
from ..base import ItmError


def configure(parser):
    sub = parser.add_subparsers(dest="action", metavar="<action>")
    sub.required = True
    logs = sub.add_parser("logs", help="the output of a session without a screen")
    logs.add_argument("session", metavar="<repo>@<n>",
                      help="the session: the repo and the issue number (<n> alone, if only one repo has it)")
    logs.add_argument("--follow", action="store_true", help="keep showing it until the session ends")
    run = sub.add_parser("_run", help=argparse.SUPPRESS)
    run.add_argument("session", metavar="<repo>@<n>")


def _logs(root, args):
    if "@" not in args.session:
        found = sorted(p.name for p in launchers.sessions_dir(root).glob("*-%s" % args.session)
                       if p.name.rsplit("-", 1)[-1] == args.session) if args.session.isdigit() else []
        if len(found) != 1:
            raise ItmError("Name the session as <repo>@<n>%s." % (
                ": there is more than one with %s (%s)" % (args.session, ", ".join(found)) if found else ""))
        repo, n = found[0].rsplit("-", 1)
        args.session = "%s@%s" % (repo, n)
    launchers.parse_name(args.session)

    def write(text):
        sys.stdout.write(text)
        sys.stdout.flush()

    launchers.follow(root, args.session, write, follow=args.follow)
    return 0


def execute(args):
    root = config.require_root()
    if args.action == "_run":
        launchers.parse_name(args.session)
        return launchers.run_session(root, args.session)
    return _logs(root, args)
