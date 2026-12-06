"""The mark of a session launched by itm autopilot.

The autopilot launches each session with ITM_AUTOPILOT_SESSION=<repo>@<n> in
its environment. It is not configuration (config.py reads no variable): it
says who is running, and with it the commands refuse what a session must not
do. itm branch, commit, sync-main, push and merge run only on the session's
repo; itm issue always adds the manual label, so that the autopilot does not
feed itself; itm api does not create or reopen issues and does not touch
labels.

A variable that is set but is not <repo>@<n> is still a session, one that owns
no repo: it fails closed.
"""
import os

from .base import ItmError
from .repos import WORKTREE_NAME_RE

MARKER = "ITM_AUTOPILOT_SESSION"


def current():
    """The mark of the autopilot session this process runs in, or "" outside
    one."""
    return os.environ.get(MARKER, "")


def require_repo(name, command):
    """Refuse when an autopilot session points `command` at a repo other than
    its own. `name` is the repo as the command receives it: <repo> or
    <repo>@<n>."""
    mark = current()
    if not mark:
        return
    own = WORKTREE_NAME_RE.match(mark)
    if not own:
        raise ItmError("%s is %r, which is not <repo>@<n>: %s does not run." % (MARKER, mark, command))
    if (name or "").split("@", 1)[0] != own.group("repo"):
        raise ItmError("This autopilot session is of %s: %s does not run on %s." % (mark, command, name))
