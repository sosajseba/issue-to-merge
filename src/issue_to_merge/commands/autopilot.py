"""The autopilot: a script, not an agent, that takes approved issues and runs
one agent session per issue up to the pull request or the merge, behind the
same controls as a manual session.

  itm autopilot status            what would be taken, what waits and why (read-only)
  itm autopilot task <n>          the issue as a session reads it: body and approvers' comments
  itm autopilot setup <repo>      the labels the repo is missing, created after a confirmation
  itm autopilot pass [--dry-run]  one round: watch, close, resume once and launch
  itm autopilot pause [--reason]  launch nothing new; resume to go on
  itm autopilot resume
  itm autopilot stop [--reason]   pause, and cut the sessions that run
  itm autopilot plan <n> --body-file <file>
                                  a session publishes its plan, with its ## Zone
  itm autopilot summary [--days N] [--quality]
                                  what it did, what stopped it, the cost, whether
                                  what was merged got it right, and what the sessions
                                  reported without stopping
  itm autopilot loop [--every 10m]
                                  a pass every few minutes, in the foreground, on every system
  itm autopilot install [--every 10m] [--enable]
                                  the system's scheduler runs the passes (systemd, launchd,
                                  the Task Scheduler); --enable turns it on
  itm autopilot permission --root <folder> [--agent codex|grok]
                                             the permission hook of a Claude Code, Codex or Grok Build session (the agent calls it)
  itm autopilot finish <n> --merged <pr>     how a session ends: its pull request was merged
  itm autopilot finish <n> --needs-person "<reason>" --cause <cause>
                                             or what it cannot decide or do on its own
  itm autopilot report <n> "<what happened>" what was not right but did not stop it: the
                                             session records it and goes on (itm report,
                                             in a manual session)
  itm autopilot logs <repo>@<n> [--follow]  the output of a session without a screen
                                             (ITM_AUTOPILOT_LAUNCHER=headless); one in tmux
                                             is seen with `tmux attach -t itm-autopilot`, one of
                                             the command launcher in its terminal window

The sessions are started through a launcher (tmux, headless, or command:
templates of the configuration that drive your terminal application), which runs
`itm autopilot _run <repo>@<n>`: the wrapper that sets the session marker and
starts the agent with an argument list, never through a shell. It is not run
by hand.

The repos, their approvers and the global settings are in
catalog/autopilot.tsv and itm.env (`itm autopilot status --help` lists
them). For issues written in another language, a row takes the headings
(depends-on=Depende de, zone=Zona) and the word for Nothing in `## Depends
on` and `## Zone` (nothing=Nada|Ninguno). With priority=<label>|..., the
issues are taken by their priority label. `permission` and `finish` are only for a session the autopilot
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
    "finish": ("finish", "how an autopilot session ends: --merged <pr> or --needs-person <reason> --cause <cause>"),
    "pass": ("autopilot.rounds", "one round: watch and close the sessions, resume one that died, launch new ones"),
    "pause": ("autopilot.rounds", "launch nothing new until resume; what runs is still watched"),
    "resume": ("autopilot.rounds", "launch again after a pause"),
    "stop": ("autopilot.rounds", "pause, and cut the sessions that run (Ctrl+C first)"),
    "plan": ("autopilot.rounds", "publish the plan of a running session on its issue, with its ## Zone"),
    "report": ("reports", "what was not right but did not stop the session, in one line; it goes on"),
    "summary": ("autopilot.summary", "what it did: sessions merged, needing a person, resumed, the cost, and whether the merges got it right"),
    "loop": ("autopilot.schedulers", "a pass every few minutes, in the foreground, until Ctrl+C"),
    "install": ("autopilot.schedulers", "the system's scheduler runs the passes; --enable turns it on"),
    "logs": ("launchers", "the output of a session without a screen; --follow until it ends"),
    # The wrapper the launcher starts: not listed in the help.
    "_run": ("launchers", None),
}


# Subcommands of a shared module whose help is the module's docstring.
LONG_HELP = ("pass", "loop", "install", "report")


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
            own = not hasattr(module, "configure_" + name.replace("-", "_")) or name in LONG_HELP
            sub = subparsers.add_parser(name, help=summary, description=module.__doc__ if own else summary,
                                        formatter_class=argparse.RawDescriptionHelpFormatter)
        configure_it(sub)


def execute(args):
    return _function(args.subcommand, "execute")[1](args)
