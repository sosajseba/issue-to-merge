"""The autopilot: a script, not an agent, that takes approved issues and runs
one agent session per issue up to the pull request or the merge, behind the
same controls as a manual session.

  itm autopilot status            what would be taken, what waits and why (read-only)
  itm autopilot task <n>          the issue as a session reads it: body and approvers' comments
  itm autopilot setup <repo>      the labels the repo is missing, created after a confirmation

The repos, their approvers and the global settings are in
catalog/autopilot.tsv and itm.env (`itm autopilot status --help` lists
them). `itm autopilot <subcommand> --help` explains each one.
"""
import argparse
import importlib

# name: (module in issue_to_merge.autopilot, one-line help). The order is the
# one of --help. A new subcommand is a module there and a row here.
SUBCOMMANDS = {
    "status": ("status", "what would be taken, what waits and why; read-only"),
    "task": ("task", "the issue as a session reads it: the body and only the approvers' comments"),
    "setup": ("setup", "the labels a repo is missing, created after a confirmation"),
}


def _module(name):
    return importlib.import_module("..autopilot." + SUBCOMMANDS[name][0], __package__)


def configure(parser):
    subparsers = parser.add_subparsers(dest="subcommand", metavar="<subcommand>")
    subparsers.required = True
    for name, (_, summary) in SUBCOMMANDS.items():
        module = _module(name)
        sub = subparsers.add_parser(name, help=summary, description=module.__doc__,
                                    formatter_class=argparse.RawDescriptionHelpFormatter)
        module.configure(sub)


def execute(args):
    return _module(args.subcommand).execute(args)
