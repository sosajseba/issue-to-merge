"""The labels of the autopilot that a repo is missing, created after a
confirmation.

  itm autopilot setup <repo> [--yes]

The labels are the ones of the repo's row in catalog/autopilot.tsv (by
default autopilot, manual, on-hold, in-progress, needs-person and revert).
It shows the missing ones and, in a terminal, asks before creating them;
without a terminal it creates them only with --yes, which an agent passes
after the person confirmed. Creating labels is a write on GitHub: it is
confirmed with the person, with the list in view. It reads the labels back
and checks that every one exists.
"""
import sys

from .. import config, github
from ..base import ItmError, info
from . import settings as autopilot_settings
from .status import missing_labels


def configure(parser):
    parser.add_argument("repo", help="a repo of catalog/autopilot.tsv")
    parser.add_argument("--yes", action="store_true",
                        help="create them without asking: only after the person confirmed")


def _interactive(stdin):
    try:
        return stdin.isatty()
    except (AttributeError, ValueError):
        return False


def execute(args, stdin=None, ask_input=input):
    root = config.require_root()
    current = autopilot_settings.load(root)
    repo = current.find(args.repo)
    gh = github.client(config.load(root))

    roles = {repo.label(role): role for role in autopilot_settings.LABEL_ROLES}
    missing = missing_labels(gh, repo)
    if not missing:
        info("%s already has every label of the autopilot: %s." % (repo.full_name, ", ".join(roles)))
        return 0
    info("%s is missing these labels:" % repo.full_name)
    for name in missing:
        info("  %s  %s" % (name, autopilot_settings.LABEL_DESCRIPTIONS[roles[name]]))
    if not args.yes:
        if not _interactive(stdin if stdin is not None else sys.stdin):
            raise ItmError("Nothing was created. Confirm the list with the person and run again with --yes.")
        if ask_input("Create them? [y/N]: ").strip().lower() not in ("y", "yes"):
            raise ItmError("Cancelled; nothing was created.")
    for name in missing:
        role = roles[name]
        gh.post(repo.base + "/labels", {"name": name, "color": autopilot_settings.LABEL_COLORS[role],
                                        "description": autopilot_settings.LABEL_DESCRIPTIONS[role]})
        info("created: %s" % name)
    still = missing_labels(gh, repo)
    if still:
        raise ItmError("These labels were not found after creating them: %s. Check them on GitHub."
                       % ", ".join(still))
    info("Every label of the autopilot exists in %s." % repo.full_name)
    return 0
